"""Store CMS endpoints (BST5.1): staff editing under /cms/blocks/ and the public read side."""

from typing import Any, cast

from django.core.files.storage import default_storage
from django.utils import timezone
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import generics, serializers
from rest_framework.parsers import JSONParser, MultiPartParser
from rest_framework.permissions import AllowAny, BasePermission
from rest_framework.request import Request
from rest_framework.response import Response

from accounts.models import User
from accounts.serializers import ErrorSerializer
from config.errors import ApiError
from config.idempotency import derive_token, idempotent
from inventory.services import money
from inventory.views import IDEMPOTENCY
from roles.permissions import action_permissions
from shop import cms
from shop.cache import cached, no_store
from shop.catalogue import public_categories
from shop.models import CmsBlock, CmsKind, CmsRevision, CmsStatus
from shop.publicauth import ApiKeyAuthentication, PublicKeyRateThrottle

ERROR = ErrorSerializer
KINDS = [k.value for k in CmsKind]


def image_url(block: CmsBlock) -> str | None:
    return str(default_storage.url(block.image)) if block.image else None


class CmsBlockSerializer(serializers.Serializer[Any]):
    id = serializers.IntegerField()
    kind = serializers.ChoiceField(choices=KINDS)
    slug = serializers.CharField(allow_blank=True)
    title = serializers.CharField(allow_blank=True)
    subtitle = serializers.CharField(allow_blank=True)
    body = serializers.CharField(allow_blank=True)
    link_url = serializers.CharField(allow_blank=True)
    button_label = serializers.CharField(allow_blank=True)
    badge = serializers.CharField(allow_blank=True)
    title_accent = serializers.CharField(allow_blank=True)
    title_end = serializers.CharField(allow_blank=True)
    accent_text = serializers.CharField(allow_blank=True)
    icon = serializers.CharField(allow_blank=True)
    group = serializers.CharField(allow_blank=True)
    category_id = serializers.IntegerField(allow_null=True)
    image_url = serializers.SerializerMethodField()
    alt_text = serializers.CharField(allow_blank=True)
    seo_title = serializers.CharField(allow_blank=True)
    seo_description = serializers.CharField(allow_blank=True)
    position = serializers.IntegerField()
    status = serializers.ChoiceField(choices=[s.value for s in CmsStatus])
    live_state = serializers.SerializerMethodField()
    starts_at = serializers.DateTimeField(allow_null=True)
    ends_at = serializers.DateTimeField(allow_null=True)
    version = serializers.IntegerField()
    item_ids = serializers.SerializerMethodField()
    updated_at = serializers.DateTimeField()

    def get_image_url(self, obj: CmsBlock) -> str | None:
        return image_url(obj)

    def get_live_state(self, obj: CmsBlock) -> str:
        return obj.live_state()

    def get_item_ids(self, obj: CmsBlock) -> list[int]:
        return list(obj.items.values_list("item_id", flat=True))


class CmsFieldsMixin(serializers.Serializer[Any]):
    slug = serializers.CharField(max_length=60, required=False, allow_blank=True)
    title = serializers.CharField(max_length=200, required=False, allow_blank=True)
    subtitle = serializers.CharField(max_length=300, required=False, allow_blank=True)
    body = serializers.CharField(max_length=20000, required=False, allow_blank=True)
    link_url = serializers.CharField(max_length=300, required=False, allow_blank=True)
    button_label = serializers.CharField(max_length=60, required=False, allow_blank=True)
    badge = serializers.CharField(max_length=60, required=False, allow_blank=True)
    title_accent = serializers.CharField(max_length=80, required=False, allow_blank=True)
    title_end = serializers.CharField(max_length=200, required=False, allow_blank=True)
    accent_text = serializers.CharField(max_length=80, required=False, allow_blank=True)
    icon = serializers.CharField(max_length=40, required=False, allow_blank=True)
    group = serializers.CharField(max_length=40, required=False, allow_blank=True)
    category_id = serializers.IntegerField(min_value=1, required=False)
    seo_title = serializers.CharField(max_length=70, required=False, allow_blank=True)
    seo_description = serializers.CharField(max_length=160, required=False, allow_blank=True)
    position = serializers.IntegerField(min_value=0, max_value=10000, required=False)
    item_ids = serializers.ListField(child=serializers.IntegerField(min_value=1), required=False)


class CmsBlockCreateSerializer(CmsFieldsMixin):
    kind = serializers.ChoiceField(choices=KINDS)


class CmsBlockUpdateSerializer(CmsFieldsMixin):
    version = serializers.IntegerField(min_value=1)


class CmsPublishSerializer(serializers.Serializer[Any]):
    starts_at = serializers.DateTimeField(required=False, allow_null=True)
    ends_at = serializers.DateTimeField(required=False, allow_null=True)


class CmsImageUploadSerializer(serializers.Serializer[Any]):
    image = serializers.FileField()
    alt_text = serializers.CharField(max_length=200)


class CmsAltSerializer(serializers.Serializer[Any]):
    alt_text = serializers.CharField(max_length=200)


class CmsRollbackSerializer(serializers.Serializer[Any]):
    version = serializers.IntegerField(min_value=1, required=False)


class CmsPreviewLinkSerializer(serializers.Serializer[Any]):
    token = serializers.CharField(help_text="Shown once; valid 24 hours. Only its hash is stored.")
    expires_at = serializers.DateTimeField()


class CmsRevisionSerializer(serializers.Serializer[Any]):
    version = serializers.IntegerField()
    reason = serializers.CharField(allow_blank=True)
    actor_name = serializers.CharField(source="actor.full_name")
    created_at = serializers.DateTimeField()


def block_body(block: CmsBlock) -> dict[str, Any]:
    fresh = CmsBlock.objects.get(pk=block.pk)
    return dict(CmsBlockSerializer(fresh).data)


def _find(block_id: int) -> CmsBlock:
    block = CmsBlock.objects.filter(pk=block_id).first()
    if block is None:
        raise ApiError(404, "not_found", "No such content block.")
    return block


class _Staff(generics.GenericAPIView[Any]):
    queryset = CmsBlock.objects.none()
    filter_backends = ()

    def get_permissions(self) -> list[BasePermission]:
        return [p() for p in action_permissions("shop.content.manage")]


class CmsBlockListView(_Staff):
    serializer_class = CmsBlockSerializer

    @extend_schema(
        operation_id="cmsBlocksList",
        tags=["store"],
        parameters=[
            OpenApiParameter("kind", str, enum=KINDS),
            OpenApiParameter("status", str, enum=["draft", "published"]),
            OpenApiParameter("live_state", str, enum=["draft", "scheduled", "live", "expired"]),
        ],
        responses={200: CmsBlockSerializer(many=True), 403: ERROR},
    )
    def get(self, request: Request) -> Response:
        qs = CmsBlock.objects.order_by("kind", "position", "id")
        kind, status = request.query_params.get("kind"), request.query_params.get("status")
        if kind in KINDS:
            qs = qs.filter(kind=kind)
        if status in ("draft", "published"):
            qs = qs.filter(status=status)
        want = request.query_params.get("live_state")
        if want in ("draft", "scheduled", "live", "expired"):
            now = timezone.now()
            rows = [b for b in qs if b.live_state(now) == want]
            page = self.paginate_queryset(rows) or []
        else:
            page = self.paginate_queryset(qs) or []
        return self.get_paginated_response(CmsBlockSerializer(page, many=True).data)

    @extend_schema(
        operation_id="cmsBlockCreate",
        tags=["store"],
        request=CmsBlockCreateSerializer,
        parameters=[IDEMPOTENCY],
        responses={201: CmsBlockSerializer, 400: ERROR, 403: ERROR, 409: ERROR},
    )
    def post(self, request: Request) -> Response:
        user = cast(User, request.user)
        serializer = CmsBlockCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = dict(serializer.validated_data)
        kind = data.pop("kind")

        def work() -> tuple[int, Any]:
            return 201, block_body(cms.create_block(request._request, user, kind, data))

        return idempotent(request, work)


class CmsBlockDetailView(_Staff):
    serializer_class = CmsBlockSerializer

    @extend_schema(
        operation_id="cmsBlockRetrieve",
        tags=["store"],
        responses={200: CmsBlockSerializer, 403: ERROR, 404: ERROR},
    )
    def get(self, request: Request, id: int) -> Response:
        return Response(block_body(_find(id)))

    @extend_schema(
        operation_id="cmsBlockUpdate",
        tags=["store"],
        request=CmsBlockUpdateSerializer,
        parameters=[IDEMPOTENCY],
        responses={200: CmsBlockSerializer, 400: ERROR, 403: ERROR, 404: ERROR, 409: ERROR},
    )
    def patch(self, request: Request, id: int) -> Response:
        user = cast(User, request.user)
        serializer = CmsBlockUpdateSerializer(data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        data = dict(serializer.validated_data)
        if "version" not in data:
            raise ApiError(400, "validation_error", "Send the block's version.", "version")
        version = data.pop("version")

        def work() -> tuple[int, Any]:
            return 200, block_body(cms.update_block(request._request, user, id, version, data))

        return idempotent(request, work)


class CmsBlockPublishView(_Staff):
    serializer_class = CmsPublishSerializer

    @extend_schema(
        operation_id="cmsBlockPublish",
        tags=["store"],
        request=CmsPublishSerializer,
        parameters=[IDEMPOTENCY],
        responses={200: CmsBlockSerializer, 400: ERROR, 403: ERROR, 404: ERROR, 409: ERROR},
    )
    def post(self, request: Request, id: int) -> Response:
        user = cast(User, request.user)
        serializer = CmsPublishSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        def work() -> tuple[int, Any]:
            block = cms.publish_block(
                request._request, user, id, starts_at=data.get("starts_at"), ends_at=data.get("ends_at")
            )
            return 200, block_body(block)

        return idempotent(request, work)


class CmsBlockUnpublishView(_Staff):
    serializer_class = CmsBlockSerializer

    @extend_schema(
        operation_id="cmsBlockUnpublish",
        tags=["store"],
        request=None,
        parameters=[IDEMPOTENCY],
        responses={200: CmsBlockSerializer, 400: ERROR, 403: ERROR, 404: ERROR, 409: ERROR},
    )
    def post(self, request: Request, id: int) -> Response:
        user = cast(User, request.user)

        def work() -> tuple[int, Any]:
            return 200, block_body(cms.unpublish_block(request._request, user, id))

        return idempotent(request, work)


class CmsBlockImageView(_Staff):
    serializer_class = CmsBlockSerializer

    parser_classes = [MultiPartParser, JSONParser]

    @extend_schema(
        operation_id="cmsBlockImageSet",
        tags=["store"],
        request={"multipart/form-data": CmsImageUploadSerializer},
        parameters=[IDEMPOTENCY],
        responses={200: CmsBlockSerializer, 400: ERROR, 403: ERROR, 404: ERROR, 409: ERROR, 413: ERROR},
    )
    def post(self, request: Request, id: int) -> Response:
        user = cast(User, request.user)
        serializer = CmsImageUploadSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        def work() -> tuple[int, Any]:
            block = cms.set_image(request._request, user, id, data["image"], data["alt_text"])
            return 200, block_body(block)

        return idempotent(request, work)

    @extend_schema(
        operation_id="cmsBlockAltTextSet",
        tags=["store"],
        request=CmsAltSerializer,
        parameters=[IDEMPOTENCY],
        responses={200: CmsBlockSerializer, 400: ERROR, 403: ERROR, 404: ERROR, 409: ERROR},
    )
    def patch(self, request: Request, id: int) -> Response:
        user = cast(User, request.user)
        serializer = CmsAltSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        alt = serializer.validated_data["alt_text"]

        def work() -> tuple[int, Any]:
            return 200, block_body(cms.set_alt_text(request._request, user, id, alt))

        return idempotent(request, work)

    @extend_schema(
        operation_id="cmsBlockImageRemove",
        tags=["store"],
        parameters=[IDEMPOTENCY],
        responses={200: CmsBlockSerializer, 400: ERROR, 403: ERROR, 404: ERROR, 409: ERROR},
    )
    def delete(self, request: Request, id: int) -> Response:
        user = cast(User, request.user)

        def work() -> tuple[int, Any]:
            return 200, block_body(cms.remove_image(request._request, user, id))

        return idempotent(request, work)


class CmsBlockRollbackView(_Staff):
    serializer_class = CmsRollbackSerializer

    @extend_schema(
        operation_id="cmsBlockRollback",
        tags=["store"],
        request=CmsRollbackSerializer,
        parameters=[IDEMPOTENCY],
        responses={200: CmsBlockSerializer, 400: ERROR, 403: ERROR, 404: ERROR, 409: ERROR},
    )
    def post(self, request: Request, id: int) -> Response:
        user = cast(User, request.user)
        serializer = CmsRollbackSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        version = serializer.validated_data.get("version")

        def work() -> tuple[int, Any]:
            return 200, block_body(cms.rollback_block(request._request, user, id, version))

        return idempotent(request, work)


class CmsBlockPreviewLinkView(_Staff):
    serializer_class = CmsPreviewLinkSerializer

    @extend_schema(
        operation_id="cmsBlockPreviewLink",
        tags=["store"],
        request=None,
        parameters=[IDEMPOTENCY],
        responses={201: CmsPreviewLinkSerializer, 400: ERROR, 403: ERROR, 404: ERROR, 409: ERROR},
    )
    def post(self, request: Request, id: int) -> Response:
        user = cast(User, request.user)
        token = derive_token(request, "cms_preview")

        def work() -> tuple[int, Any]:
            block, _raw = cms.make_preview_token(request._request, user, id, token)
            return 201, {
                "expires_at": block.preview_expires_at.isoformat() if block.preview_expires_at else None
            }

        return idempotent(request, work, secrets=lambda: {"token": token})


class CmsBlockRevisionsView(_Staff):
    serializer_class = CmsRevisionSerializer

    @extend_schema(
        operation_id="cmsBlockRevisions",
        tags=["store"],
        responses={200: CmsRevisionSerializer(many=True), 403: ERROR, 404: ERROR},
    )
    def get(self, request: Request, id: int) -> Response:
        block = _find(id)
        rows = CmsRevision.objects.filter(block=block).select_related("actor").order_by("-version")
        page = self.paginate_queryset(rows) or []
        return self.get_paginated_response(CmsRevisionSerializer(page, many=True).data)


# ---- public side ------------------------------------------------------------------------------------------


class PublicCmsItemSerializer(serializers.Serializer[Any]):
    id = serializers.IntegerField()
    sku = serializers.CharField()
    name = serializers.CharField()
    image_url = serializers.CharField(allow_null=True)
    max_price = serializers.CharField(allow_null=True)


class PublicCmsBlockSerializer(serializers.Serializer[Any]):
    id = serializers.IntegerField()
    kind = serializers.ChoiceField(choices=KINDS)
    slug = serializers.CharField(allow_blank=True)
    title = serializers.CharField(allow_blank=True)
    subtitle = serializers.CharField(allow_blank=True)
    body = serializers.CharField(allow_blank=True)
    link_url = serializers.CharField(allow_blank=True)
    button_label = serializers.CharField(allow_blank=True)
    badge = serializers.CharField(allow_blank=True)
    title_accent = serializers.CharField(allow_blank=True)
    title_end = serializers.CharField(allow_blank=True)
    accent_text = serializers.CharField(allow_blank=True)
    icon = serializers.CharField(allow_blank=True)
    group = serializers.CharField(allow_blank=True)
    category_id = serializers.IntegerField(allow_null=True)
    category_name = serializers.CharField(allow_null=True)
    image_url = serializers.CharField(allow_null=True)
    alt_text = serializers.CharField(allow_blank=True)
    seo_title = serializers.CharField(allow_blank=True)
    seo_description = serializers.CharField(allow_blank=True)
    position = serializers.IntegerField()
    items = PublicCmsItemSerializer(many=True)


class PublicContentSerializer(serializers.Serializer[Any]):
    announcement = PublicCmsBlockSerializer(allow_null=True)
    banners = PublicCmsBlockSerializer(many=True)
    slides = PublicCmsBlockSerializer(many=True)
    promos = PublicCmsBlockSerializer(many=True)
    collections = PublicCmsBlockSerializer(many=True)
    pages = PublicCmsBlockSerializer(many=True)
    category_tiles = PublicCmsBlockSerializer(many=True)
    menu = PublicCmsBlockSerializer(many=True)
    footer = PublicCmsBlockSerializer(many=True)
    social = PublicCmsBlockSerializer(many=True)
    trust = PublicCmsBlockSerializer(many=True)


def public_block(block: CmsBlock, *, with_body: bool = True, with_items: bool = True) -> dict[str, Any]:
    from inventory.pricing import effective_ranges

    items: list[dict[str, Any]] = []
    if with_items and block.kind == CmsKind.COLLECTION:
        rows = cms.published_collection_items(block)
        ranges = effective_ranges([i.pk for i in rows], None)
        for item in rows:
            found = ranges.get(item.pk)
            items.append(
                {
                    "id": item.pk,
                    "sku": item.sku,
                    "name": item.name,
                    "image_url": str(default_storage.url(item.image)) if item.image else None,
                    "max_price": None if found is None else money(found.max_price),
                }
            )
    return {
        "id": block.pk,
        "kind": block.kind,
        "slug": block.slug,
        "title": block.title,
        "subtitle": block.subtitle,
        "body": block.body if with_body else "",
        "link_url": block.link_url,
        "button_label": block.button_label,
        "badge": block.badge,
        "title_accent": block.title_accent,
        "title_end": block.title_end,
        "accent_text": block.accent_text,
        "icon": block.icon,
        "group": block.group,
        "category_id": block.category_id,
        "category_name": block.category.name if block.category else None,
        "image_url": image_url(block),
        "alt_text": block.alt_text,
        "seo_title": block.seo_title,
        "seo_description": block.seo_description,
        "position": block.position,
        "items": items,
    }


class _PublicCms(generics.GenericAPIView[Any]):
    queryset = CmsBlock.objects.none()
    authentication_classes = [ApiKeyAuthentication]
    permission_classes = [AllowAny]
    throttle_classes = [PublicKeyRateThrottle]
    filter_backends = ()
    pagination_class = None


class PublicContentView(_PublicCms):
    serializer_class = PublicContentSerializer

    @extend_schema(
        operation_id="publicContentRetrieve",
        tags=["public"],
        auth=[],
        responses={200: PublicContentSerializer, 401: ERROR, 429: ERROR},
    )
    def get(self, request: Request) -> Response:
        live = list(cms.live_blocks().select_related("category").order_by("position", "id"))
        shown_categories = {c.pk for c in public_categories()}
        by_kind: dict[str, list[CmsBlock]] = {k: [] for k in KINDS}
        for block in live:
            by_kind[block.kind].append(block)
        announcement = by_kind["announcement"][0] if by_kind["announcement"] else None
        body = {
            "announcement": public_block(announcement) if announcement else None,
            "banners": [public_block(b) for b in by_kind["banner"]],
            "slides": [public_block(b) for b in by_kind["slide"]],
            "promos": [public_block(b) for b in by_kind["promo"]],
            "collections": [public_block(b) for b in by_kind["collection"]],
            # the page list carries no body: the page itself is /public/pages/{slug}/
            "pages": [public_block(b, with_body=False) for b in by_kind["page"]],
            # a tile shows only while its category holds a published item (the same rule as the category list)
            "category_tiles": [
                public_block(b) for b in by_kind["category_tile"] if b.category_id in shown_categories
            ],
            "menu": [public_block(b) for b in by_kind["menu"]],
            "footer": [public_block(b) for b in by_kind["footer"]],
            "social": [public_block(b) for b in by_kind["social"]],
            "trust": [public_block(b) for b in by_kind["trust"]],
        }
        return cached(request, body)


class PublicPageView(_PublicCms):
    serializer_class = PublicCmsBlockSerializer

    @extend_schema(
        operation_id="publicPageRetrieve",
        tags=["public"],
        auth=[],
        responses={200: PublicCmsBlockSerializer, 401: ERROR, 404: ERROR, 429: ERROR},
    )
    def get(self, request: Request, slug: str) -> Response:
        block = cms.live_blocks(CmsKind.PAGE).filter(slug=slug).first()
        if block is None:
            raise ApiError(404, "not_found", "Not found.")
        return cached(request, public_block(block))


class PublicPreviewView(_PublicCms):
    serializer_class = PublicCmsBlockSerializer

    @extend_schema(
        operation_id="publicPreviewRetrieve",
        tags=["public"],
        auth=[],
        responses={200: PublicCmsBlockSerializer, 401: ERROR, 404: ERROR, 429: ERROR},
    )
    def get(self, request: Request, token: str) -> Response:
        block = cms.find_by_preview(token)
        if block is None:
            raise ApiError(404, "not_found", "Not found.")
        return no_store(Response(public_block(block)))

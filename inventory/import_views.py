"""CSV import API (B6.4; PERMISSION_TABLE rows 19, 20): Super Admin and Warehouse Admin only."""

from typing import Any, cast

from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter, OpenApiResponse, extend_schema
from rest_framework import serializers
from rest_framework.parsers import JSONParser, MultiPartParser
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.models import User
from accounts.serializers import ErrorSerializer
from config.idempotency import idempotent, operation_id_for
from inventory import import_review, imports
from roles.permissions import action_permissions

ERROR = OpenApiResponse(ErrorSerializer)
IDEMPOTENCY = OpenApiParameter("Idempotency-Key", OpenApiTypes.UUID, OpenApiParameter.HEADER, required=True)


class ImportErrorSerializer(serializers.Serializer[object]):
    row = serializers.IntegerField(help_text="CSV row number; the header is row 1.")
    field = serializers.CharField(allow_null=True)
    message = serializers.CharField()


class ImportReportSerializer(serializers.Serializer[object]):
    dry_run = serializers.BooleanField()
    committed = serializers.BooleanField()
    batch_reference = serializers.CharField(allow_null=True)
    location_id = serializers.IntegerField()
    rows = serializers.IntegerField()
    items_created = serializers.IntegerField()
    items_existing = serializers.IntegerField()
    opening_quantity_total = serializers.IntegerField()
    errors = ImportErrorSerializer(many=True)  # type: ignore[assignment]  # the contract's key


class ImportRequestSerializer(serializers.Serializer[object]):
    file = serializers.FileField()
    # A string, not a BooleanField: an absent form field must never read as "false" and commit.
    dry_run = serializers.ChoiceField(choices=["true", "false"])
    location_id = serializers.IntegerField(required=False, min_value=1)


class ItemImportView(APIView):
    permission_classes = action_permissions("items.import")  # SA, WA (rows 19, 20)
    parser_classes = [MultiPartParser]

    @extend_schema(
        operation_id="itemImportsCreate",
        tags=["imports"],
        parameters=[IDEMPOTENCY],
        request={"multipart/form-data": ImportRequestSerializer},
        responses={200: ImportReportSerializer, 400: ERROR, 401: ERROR, 403: ERROR, 409: ERROR, 413: ERROR},
    )
    def post(self, request: Request) -> Response:
        data = ImportRequestSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        operation_id = operation_id_for(request)

        def work() -> tuple[int, dict[str, Any]]:
            report = imports.import_items(
                request._request,
                cast(User, request.user),
                upload=data.validated_data["file"],
                location_id=data.validated_data.get("location_id"),
                dry_run=data.validated_data["dry_run"] == "true",
                operation_id=operation_id,
            )
            return 200, report

        return idempotent(request, work)


# ---- CR10 (B17.2): review, fix, confirm ---------------------------------------------------------------


class ReviewRowSerializer(serializers.Serializer[object]):
    row = serializers.IntegerField(min_value=2, help_text="CSV row number; the header is row 1.")
    cells = serializers.DictField(child=serializers.CharField(allow_blank=True), help_text="Column to text.")


class FieldProblemSerializer(serializers.Serializer[object]):
    field = serializers.CharField(allow_blank=True)
    message = serializers.CharField()


class FixRowSerializer(ReviewRowSerializer):
    errors = FieldProblemSerializer(many=True)  # type: ignore[assignment]


class DuplicateRowSerializer(ReviewRowSerializer):
    reason = serializers.CharField()
    of_row = serializers.IntegerField(allow_null=True)
    of_sku = serializers.CharField(allow_null=True)


class ReviewReportSerializer(serializers.Serializer[object]):
    location_id = serializers.IntegerField()
    rows = serializers.IntegerField()
    ready = ReviewRowSerializer(many=True)
    to_fix = FixRowSerializer(many=True)
    duplicates = DuplicateRowSerializer(many=True)
    ignored_columns = serializers.ListField(child=serializers.CharField())
    committed = serializers.BooleanField()
    batch_reference = serializers.CharField(allow_null=True)


class ConfirmReportSerializer(ReviewReportSerializer):
    imported = serializers.IntegerField()
    items_created = serializers.IntegerField()
    items_existing = serializers.IntegerField()
    opening_quantity_total = serializers.IntegerField()


class ReviewRequestSerializer(serializers.Serializer[object]):
    file = serializers.FileField()
    location_id = serializers.IntegerField(required=False, min_value=1)


class ConfirmRequestSerializer(serializers.Serializer[object]):
    rows = ReviewRowSerializer(many=True)
    location_id = serializers.IntegerField(required=False, min_value=1)
    file_name = serializers.CharField(max_length=255, required=False, allow_blank=True, default="")


class ItemImportReviewView(APIView):
    permission_classes = action_permissions("items.import")  # SA, WA (rows 19, 20)
    parser_classes = [MultiPartParser]

    @extend_schema(
        operation_id="itemImportsReview",
        tags=["imports"],
        parameters=[IDEMPOTENCY],
        request={"multipart/form-data": ReviewRequestSerializer},
        responses={200: ReviewReportSerializer, 400: ERROR, 401: ERROR, 403: ERROR, 413: ERROR},
    )
    def post(self, request: Request) -> Response:
        data = ReviewRequestSerializer(data=request.data)
        data.is_valid(raise_exception=True)

        def work() -> tuple[int, dict[str, Any]]:
            report = import_review.review_items(
                request._request,
                cast(User, request.user),
                upload=data.validated_data["file"],
                location_id=data.validated_data.get("location_id"),
            )
            return 200, report

        return idempotent(request, work)


class ItemImportConfirmView(APIView):
    permission_classes = action_permissions("items.import")
    parser_classes = [JSONParser]

    @extend_schema(
        operation_id="itemImportsConfirm",
        tags=["imports"],
        parameters=[IDEMPOTENCY],
        request=ConfirmRequestSerializer,
        responses={200: ConfirmReportSerializer, 400: ERROR, 401: ERROR, 403: ERROR, 409: ERROR},
    )
    def post(self, request: Request) -> Response:
        data = ConfirmRequestSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        operation_id = operation_id_for(request)

        def work() -> tuple[int, dict[str, Any]]:
            report = import_review.confirm_items(
                request._request,
                cast(User, request.user),
                rows=data.validated_data["rows"],
                location_id=data.validated_data.get("location_id"),
                file_name=data.validated_data["file_name"],
                operation_id=operation_id,
            )
            return 200, report

        return idempotent(request, work)

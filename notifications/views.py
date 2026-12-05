"""Notification endpoints (B12.10): the caller's own inbox, newest first, and mark-read.

Every query starts from `inbox(user)`, so another user's row is a 404, never a 403 that confirms it exists.
"""

from typing import Any, cast

from django.utils import timezone
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter, OpenApiResponse, extend_schema
from rest_framework import generics, serializers
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.models import User
from accounts.serializers import ErrorSerializer
from config.errors import ApiError
from config.idempotency import idempotent
from notifications.models import Notification
from notifications.services import inbox
from roles.permissions import action_permissions

ERROR = OpenApiResponse(ErrorSerializer)
IDEMPOTENCY = OpenApiParameter("Idempotency-Key", OpenApiTypes.UUID, OpenApiParameter.HEADER, required=True)
ID_PARAM = OpenApiParameter("id", OpenApiTypes.INT, OpenApiParameter.PATH)


class NotificationSerializer(serializers.ModelSerializer[Notification]):
    is_read = serializers.SerializerMethodField()

    class Meta:
        model = Notification
        fields = ["id", "type", "payload", "created_at", "read_at", "is_read"]

    def get_is_read(self, obj: Notification) -> bool:
        return obj.read_at is not None


class NotificationQuerySerializer(serializers.Serializer[object]):
    unread = serializers.BooleanField(required=False)
    type = serializers.CharField(required=False, max_length=60)


class MarkAllReadResultSerializer(serializers.Serializer[object]):
    marked = serializers.IntegerField()


class NotificationListView(generics.GenericAPIView[Notification]):
    filter_backends = ()
    permission_classes = action_permissions("notifications.view")
    serializer_class = NotificationSerializer

    @extend_schema(
        operation_id="notificationsList",
        tags=["notifications"],
        parameters=[NotificationQuerySerializer],
        responses={200: NotificationSerializer(many=True), 400: ERROR, 401: ERROR, 403: ERROR},
    )
    def get(self, request: Request) -> Response:
        query = NotificationQuerySerializer(data=request.query_params)
        query.is_valid(raise_exception=True)
        params = query.validated_data
        qs = inbox(cast(User, request.user))
        if "unread" in request.query_params:  # DRF reads an absent query boolean as False, so check the key
            qs = qs.filter(read_at__isnull=params["unread"])
        if "type" in params:
            qs = qs.filter(type=params["type"])
        page = self.paginate_queryset(qs)
        return self.get_paginated_response(self.get_serializer(page, many=True).data)


class NotificationReadView(APIView):
    permission_classes = action_permissions("notifications.view")

    @extend_schema(
        operation_id="notificationsMarkRead",
        tags=["notifications"],
        parameters=[ID_PARAM, IDEMPOTENCY],
        request=None,
        responses={200: NotificationSerializer, 400: ERROR, 401: ERROR, 403: ERROR, 404: ERROR, 409: ERROR},
    )
    def post(self, request: Request, id: int) -> Response:
        user = cast(User, request.user)

        def work() -> tuple[int, dict[str, Any]]:
            row = inbox(user).filter(pk=id).first()
            if row is None:
                raise ApiError(404, "not_found", "Not found.")
            if row.read_at is None:  # already read: the first read time stays
                Notification.objects.filter(pk=row.pk, read_at__isnull=True).update(read_at=timezone.now())
                row.refresh_from_db()
            return 200, dict(NotificationSerializer(row).data)

        return idempotent(request, work)


class NotificationReadAllView(APIView):
    permission_classes = action_permissions("notifications.view")

    @extend_schema(
        operation_id="notificationsMarkAllRead",
        tags=["notifications"],
        parameters=[IDEMPOTENCY],
        request=None,
        responses={200: MarkAllReadResultSerializer, 400: ERROR, 401: ERROR, 403: ERROR, 409: ERROR},
    )
    def post(self, request: Request) -> Response:
        user = cast(User, request.user)

        def work() -> tuple[int, dict[str, Any]]:
            marked = inbox(user).filter(read_at__isnull=True).update(read_at=timezone.now())
            return 200, {"marked": marked}

        return idempotent(request, work)

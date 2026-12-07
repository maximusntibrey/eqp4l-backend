"""Receipt sharing endpoints for staff (B15.2): create a link or e-mail share, list shares, revoke. The
holder-facing public endpoints are in `sales.public_views`. Scope is the receipt download rule (M14): SA any
branch, BA and FS the own branch; another branch's receipt is a 404."""

from typing import Any, cast

from django.conf import settings
from django.utils import timezone
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter, OpenApiResponse, extend_schema
from rest_framework import serializers
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.models import User
from accounts.serializers import ErrorSerializer
from audit.services import record_event
from config.errors import ApiError
from config.idempotency import derive_token, idempotent
from notifications.services import notify_safe
from roles.permissions import action_permissions
from roles.services import active_role
from sales import sharing
from sales.models import EmailStatus, Receipt, ReceiptShare, ShareChannel
from sales.views import IDEMPOTENCY, _in_scope

ERROR = OpenApiResponse(ErrorSerializer)
SHARE_STATUS_CHOICES = ["active", "expired", "revoked"]
NUMBER = OpenApiParameter("number", OpenApiTypes.STR, OpenApiParameter.PATH)


class ShareCreateSerializer(serializers.Serializer[object]):
    channel = serializers.ChoiceField(choices=ShareChannel.choices)
    email = serializers.CharField(required=False, allow_blank=True, max_length=254)
    expires_in_hours = serializers.IntegerField(required=False, min_value=1)


class ShareSerializer(serializers.Serializer[object]):
    id = serializers.IntegerField()
    channel = serializers.ChoiceField(choices=ShareChannel.choices)
    email_status = serializers.ChoiceField(choices=EmailStatus.choices, allow_blank=True)
    created_at = serializers.DateTimeField()
    expires_at = serializers.DateTimeField()
    revoked_at = serializers.DateTimeField(allow_null=True)
    status = serializers.ChoiceField(choices=SHARE_STATUS_CHOICES)
    view_count = serializers.IntegerField()
    last_viewed_at = serializers.DateTimeField(allow_null=True)


class ShareCreatedSerializer(ShareSerializer):
    token = serializers.CharField(help_text="Shown only in the answer to the request that created the share.")
    link = serializers.CharField()


def _receipt_or_404(request: Request, number: str) -> Receipt:
    receipt = (
        Receipt.objects.filter(number=number, sale__in=_in_scope(request)).select_related("sale").first()
    )
    if receipt is None:
        raise ApiError(404, "not_found", "No such receipt.")
    return receipt


def _share_data(share: ReceiptShare) -> dict[str, Any]:
    return {
        "id": share.pk,
        "channel": share.channel,
        "email_status": share.email_status,
        "created_at": share.created_at,
        "expires_at": share.expires_at,
        "revoked_at": share.revoked_at,
        "status": sharing.status_of(share),
        "view_count": share.view_count,
        "last_viewed_at": share.last_viewed_at,
    }


class ReceiptShareListCreateView(APIView):
    permission_classes = action_permissions("receipts.download")

    @extend_schema(
        operation_id="receiptSharesList",
        tags=["sales"],
        parameters=[NUMBER],
        responses={200: ShareSerializer(many=True), 401: ERROR, 403: ERROR, 404: ERROR},
    )
    def get(self, request: Request, number: str) -> Response:
        receipt = _receipt_or_404(request, number)
        shares = receipt.shares.order_by("-id")
        return Response([ShareSerializer(_share_data(s)).data for s in shares])

    @extend_schema(
        operation_id="receiptSharesCreate",
        tags=["sales"],
        parameters=[NUMBER, IDEMPOTENCY],
        request=ShareCreateSerializer,
        responses={201: ShareCreatedSerializer, 400: ERROR, 401: ERROR, 403: ERROR, 404: ERROR, 409: ERROR},
    )
    def post(self, request: Request, number: str) -> Response:
        data = ShareCreateSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        receipt = _receipt_or_404(request, number)
        channel = data.validated_data["channel"]
        hours = data.validated_data.get("expires_in_hours", settings.RECEIPT_SHARE_DEFAULT_HOURS)
        if hours > settings.RECEIPT_SHARE_MAX_HOURS:
            raise ApiError(
                400,
                "validation_error",
                f"A link can last at most {settings.RECEIPT_SHARE_MAX_HOURS // 24} days.",
                "expires_in_hours",
            )
        address = ""
        if channel == ShareChannel.EMAIL:
            customer = receipt.snapshot.get("customer") or {}
            address = (data.validated_data.get("email") or customer.get("email") or "").strip()
            if not address:
                raise ApiError(400, "validation_error", "Enter the e-mail address to send to.", "email")
            try:
                address = sharing.clean_email(address)
            except ValueError as error:
                raise ApiError(400, "validation_error", str(error), "email") from None
        user = cast(User, request.user)
        token = derive_token(request, "receipt-share")

        def work() -> tuple[int, dict[str, Any]]:
            share = sharing.create_share(
                receipt=receipt, user=user, token=token, channel=channel, hours=hours
            )
            if channel == ShareChannel.EMAIL:
                share.email_status = sharing.send_receipt_email(share, token, address)
                share.save(update_fields=["email_status"])
                if share.email_status == EmailStatus.FAILED:
                    notify_safe(
                        "receipt_email_failed",
                        recipient=user,
                        payload={"receipt_number": receipt.number, "share_id": share.pk},
                        dedupe_key=f"receipt-email-failed-{share.pk}",
                    )
            record_event(
                "receipt_shared",
                request=request._request,
                actor=user,
                actor_role=active_role(user) or "",
                location=receipt.sale.location,
                target_type="receipt",
                target_ref=receipt.number,
                after={
                    "share_id": share.pk,
                    "channel": channel,
                    "expires_at": share.expires_at.isoformat(),
                    "email_status": share.email_status,
                },
            )
            return 201, dict(ShareSerializer(_share_data(share)).data)

        def secret() -> dict[str, Any]:
            return {"token": token, "link": sharing.link_for(token)}

        return idempotent(request, work, secrets=secret)


class ReceiptShareRevokeView(APIView):
    permission_classes = action_permissions("receipts.download")

    @extend_schema(
        operation_id="receiptSharesRevoke",
        tags=["sales"],
        parameters=[NUMBER, OpenApiParameter("id", OpenApiTypes.INT, OpenApiParameter.PATH), IDEMPOTENCY],
        request=None,
        responses={200: ShareSerializer, 401: ERROR, 403: ERROR, 404: ERROR, 409: ERROR},
    )
    def post(self, request: Request, number: str, id: int) -> Response:
        receipt = _receipt_or_404(request, number)
        user = cast(User, request.user)

        def work() -> tuple[int, dict[str, Any]]:
            share = ReceiptShare.objects.select_for_update().filter(pk=id, receipt=receipt).first()
            if share is None:
                raise ApiError(404, "not_found", "No such share.")
            if share.revoked_at is None:
                share.revoked_at, share.revoked_by = timezone.now(), user
                share.save(update_fields=["revoked_at", "revoked_by"])
                record_event(
                    "receipt_share_revoked",
                    request=request._request,
                    actor=user,
                    actor_role=active_role(user) or "",
                    location=receipt.sale.location,
                    target_type="receipt",
                    target_ref=receipt.number,
                    after={"share_id": share.pk},
                )
            return 200, dict(ShareSerializer(_share_data(share)).data)

        return idempotent(request, work)

"""The public receipt endpoints (B15.2, O3.15): no login, opened by a secret link.

- An unknown, malformed, expired or revoked token gets the same 404 body.
- Throttled per client address (scope `public`, per-process cache), and a stricter limit counts only the
  misses (`public_miss`) in a database table, so the count is atomic and shared by every worker and survives a
  restart. Limit: fixed windows (a burst across a window edge can get up to twice the limit).
- Responses carry no-store, noindex, no-referrer, nosniff and a locked-down CSP.
- The view never holds the minimum, the cost or a discount (the snapshot never had them); the customer's
  phone and e-mail are removed.
"""

import time
from typing import Any

from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import F
from django.http import HttpResponse
from django.utils import timezone
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter, OpenApiResponse, extend_schema
from rest_framework.exceptions import Throttled
from rest_framework.permissions import AllowAny
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.serializers import ErrorSerializer
from config.clientip import client_ip
from config.errors import ApiError
from config.throttling import PublicRateThrottle
from reports.files import IgnoreAcceptNegotiation, file_response
from reports.render import receipt_pdf
from sales import sharing
from sales.models import PublicMiss, ReceiptShare

ERROR = OpenApiResponse(ErrorSerializer)
TOKEN = OpenApiParameter("token", OpenApiTypes.STR, OpenApiParameter.PATH)
PUBLIC_HEADERS = {
    "Cache-Control": "no-store",
    "X-Robots-Tag": "noindex, nofollow, noarchive",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
    "Content-Security-Policy": "default-src 'none'; frame-ancestors 'none'; base-uri 'none'",
}


def _miss_window() -> tuple[int, int]:
    rate = settings.THROTTLE_RATES.get("public_miss", "10/min")
    limit, window = PublicRateThrottle().parse_rate(rate)
    return int(limit or 0), int(window or 60)


def _client(request: Request) -> str:
    return (client_ip(request) or "unknown")[:64]


def _check_not_blocked(request: Request) -> None:
    limit, window = _miss_window()
    now = time.time()
    bucket = int(now // window)
    count = (
        PublicMiss.objects.filter(key=_client(request), bucket=bucket).values_list("count", flat=True).first()
    )
    if (count or 0) >= limit:
        raise Throttled(wait=max(1, int(window - (now % window))))


def _record_miss(request: Request) -> None:
    """Count one miss atomically in the database (an UPDATE with F(), or an insert that loses a race and
    retries as an update), so concurrent misses from any worker are all counted. Fixed windows."""
    _, window = _miss_window()
    now = time.time()
    bucket = int(now // window)
    key = _client(request)
    for _ in range(3):
        if PublicMiss.objects.filter(key=key, bucket=bucket).update(count=F("count") + 1):
            break
        try:
            with transaction.atomic():
                PublicMiss.objects.create(key=key, bucket=bucket, count=1)
            break
        except IntegrityError:
            continue
    PublicMiss.objects.filter(bucket__lt=bucket - 1).delete()  # old windows are not needed


def _live_share(request: Request, token: str) -> ReceiptShare:
    _check_not_blocked(request)
    share = sharing.find_active(token)
    if share is None:
        _record_miss(request)
        raise ApiError(404, "not_found", "This link is not valid.")
    ReceiptShare.objects.filter(pk=share.pk).update(
        view_count=F("view_count") + 1, last_viewed_at=timezone.now()
    )
    return share


class _PublicView(APIView):
    authentication_classes: list[Any] = []
    permission_classes = [AllowAny]
    throttle_classes = [PublicRateThrottle]

    def finalize_response(self, request: Request, response: Any, *args: Any, **kwargs: Any) -> Any:
        response = super().finalize_response(request, response, *args, **kwargs)
        for key, value in PUBLIC_HEADERS.items():
            response[key] = value
        return response


class PublicReceiptView(_PublicView):
    @extend_schema(
        operation_id="publicReceiptRead",
        tags=["public"],
        parameters=[TOKEN],
        responses={200: OpenApiResponse(response=OpenApiTypes.OBJECT), 404: ERROR, 429: ERROR},
    )
    def get(self, request: Request, token: str) -> Response:
        share = _live_share(request, token)
        receipt = share.receipt
        return Response(
            {
                "number": receipt.number,
                "kind": receipt.kind,
                "issued_at": receipt.issued_at,
                "expires_at": share.expires_at,
                "snapshot": sharing.public_snapshot(receipt.snapshot),
            }
        )


class PublicReceiptPdfView(_PublicView):
    content_negotiation_class = IgnoreAcceptNegotiation

    @extend_schema(
        operation_id="publicReceiptPdf",
        tags=["public"],
        parameters=[TOKEN],
        responses={200: OpenApiResponse(response=OpenApiTypes.BINARY), 404: ERROR, 429: ERROR},
    )
    def get(self, request: Request, token: str) -> HttpResponse:
        receipt = _live_share(request, token).receipt
        return file_response(
            receipt_pdf(sharing.public_snapshot(receipt.snapshot), receipt.number),
            "pdf",
            f"{receipt.number}.pdf",
        )

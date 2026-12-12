"""Quote endpoints (BSV1.4): `/service-jobs/{id}/quotes/` and its revision actions."""

from typing import Any, cast

from drf_spectacular.utils import extend_schema
from rest_framework import generics
from rest_framework.permissions import BasePermission
from rest_framework.request import Request
from rest_framework.response import Response

from accounts.models import User
from accounts.serializers import ErrorSerializer
from config.errors import ApiError
from config.idempotency import idempotent
from inventory.views import IDEMPOTENCY
from services import jobs, money, quotes
from services.flag import service_permissions
from services.models import ServiceJob, ServiceQuote
from services.quote_serializers import (
    QuoteApproveSerializer,
    QuoteCreateSerializer,
    QuoteDeclineSerializer,
    QuoteSerializer,
    QuoteUpdateSerializer,
)

ERROR = ErrorSerializer
QUOTE_ERRORS = {400: ERROR, 403: ERROR, 404: ERROR, 409: ERROR}


def _job(user: User, session: Any, job_id: int) -> ServiceJob:
    job = jobs.job_queryset(user, session).filter(pk=job_id).first()
    if job is None:
        raise ApiError(404, "not_found", "No such job.")
    return job


def quote_body(quote: ServiceQuote) -> dict[str, Any]:
    fresh = ServiceQuote.objects.select_related("job", "created_by", "approval_recorded_by").get(pk=quote.pk)
    current = money.current_quote(fresh.job)
    ctx = {"current_id": current.pk if current else None}
    return dict(QuoteSerializer(fresh, context=ctx).data)


class QuoteListView(generics.GenericAPIView[Any]):
    queryset = ServiceQuote.objects.none()
    serializer_class = QuoteSerializer
    filter_backends = ()

    def get_permissions(self) -> list[BasePermission]:
        action = "services.view" if self.request.method == "GET" else "services.manage"
        return [p() for p in service_permissions(action)]

    @extend_schema(
        operation_id="serviceQuotesList",
        tags=["services"],
        responses={200: QuoteSerializer(many=True), 403: ERROR, 404: ERROR},
    )
    def get(self, request: Request, id: int) -> Response:
        user = cast(User, request.user)
        job = _job(user, request.session, id)
        qs = job.quotes.select_related("job", "created_by", "approval_recorded_by").order_by("-revision")
        page = self.paginate_queryset(qs) or []
        current = money.current_quote(job)
        ctx = {"current_id": current.pk if current else None}
        return self.get_paginated_response(QuoteSerializer(page, many=True, context=ctx).data)

    @extend_schema(
        operation_id="serviceQuoteCreate",
        tags=["services"],
        request=QuoteCreateSerializer,
        parameters=[IDEMPOTENCY],
        responses={201: QuoteSerializer, **QUOTE_ERRORS},
    )
    def post(self, request: Request, id: int) -> Response:
        user = cast(User, request.user)
        serializer = QuoteCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = dict(serializer.validated_data)

        def work() -> tuple[int, Any]:
            quote = quotes.create_quote(request._request, user, request.session, id, data)
            return 201, quote_body(quote)

        return idempotent(request, work)


class QuoteDetailView(generics.GenericAPIView[Any]):
    queryset = ServiceQuote.objects.none()
    serializer_class = QuoteSerializer

    def get_permissions(self) -> list[BasePermission]:
        action = "services.view" if self.request.method == "GET" else "services.manage"
        return [p() for p in service_permissions(action)]

    @extend_schema(
        operation_id="serviceQuoteRetrieve",
        tags=["services"],
        responses={200: QuoteSerializer, 403: ERROR, 404: ERROR},
    )
    def get(self, request: Request, id: int, revision: int) -> Response:
        user = cast(User, request.user)
        job = _job(user, request.session, id)
        return Response(quote_body(quotes.find_quote(job, revision)))

    @extend_schema(
        operation_id="serviceQuoteUpdate",
        tags=["services"],
        request=QuoteUpdateSerializer,
        parameters=[IDEMPOTENCY],
        responses={200: QuoteSerializer, **QUOTE_ERRORS},
    )
    def patch(self, request: Request, id: int, revision: int) -> Response:
        user = cast(User, request.user)
        serializer = QuoteUpdateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = dict(serializer.validated_data)
        if not data:
            raise ApiError(400, "validation_error", "Send a field to change.", "lines")

        def work() -> tuple[int, Any]:
            quote = quotes.update_quote(request._request, user, request.session, id, revision, data)
            return 200, quote_body(quote)

        return idempotent(request, work)


class _QuoteActionView(generics.GenericAPIView[Any]):
    queryset = ServiceQuote.objects.none()
    serializer_class = QuoteSerializer

    def get_permissions(self) -> list[BasePermission]:
        return [p() for p in service_permissions("services.manage")]


class QuoteIssueView(_QuoteActionView):
    @extend_schema(
        operation_id="serviceQuoteIssue",
        tags=["services"],
        request=None,
        parameters=[IDEMPOTENCY],
        responses={200: QuoteSerializer, **QUOTE_ERRORS},
    )
    def post(self, request: Request, id: int, revision: int) -> Response:
        user = cast(User, request.user)

        def work() -> tuple[int, Any]:
            quote = quotes.issue_quote(request._request, user, request.session, id, revision)
            return 200, quote_body(quote)

        return idempotent(request, work)


class QuoteApproveView(_QuoteActionView):
    @extend_schema(
        operation_id="serviceQuoteApprove",
        tags=["services"],
        request=QuoteApproveSerializer,
        parameters=[IDEMPOTENCY],
        responses={200: QuoteSerializer, **QUOTE_ERRORS},
    )
    def post(self, request: Request, id: int, revision: int) -> Response:
        user = cast(User, request.user)
        serializer = QuoteApproveSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = dict(serializer.validated_data)

        def work() -> tuple[int, Any]:
            quote = quotes.approve_quote(request._request, user, request.session, id, revision, data)
            return 200, quote_body(quote)

        return idempotent(request, work)


class QuoteDeclineView(_QuoteActionView):
    @extend_schema(
        operation_id="serviceQuoteDecline",
        tags=["services"],
        request=QuoteDeclineSerializer,
        parameters=[IDEMPOTENCY],
        responses={200: QuoteSerializer, **QUOTE_ERRORS},
    )
    def post(self, request: Request, id: int, revision: int) -> Response:
        user = cast(User, request.user)
        serializer = QuoteDeclineSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        reason = str(serializer.validated_data["reason"])

        def work() -> tuple[int, Any]:
            quote = quotes.decline_quote(request._request, user, request.session, id, revision, reason)
            return 200, quote_body(quote)

        return idempotent(request, work)

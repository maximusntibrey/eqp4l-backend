"""Branch adjustment requests API (B16.1; matrix rows M27 and M28).

Request: Front Staff and Branch Admin (own branch), Super Admin. Decide: Branch Admin (own branch, never their
own request) and Super Admin. Reads follow the same scope; out of scope is 404. No cost appears anywhere.
"""

from typing import Any, cast

from django.shortcuts import get_object_or_404
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import generics, serializers
from rest_framework.permissions import BasePermission
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.models import User
from config.errors import ApiError
from config.idempotency import idempotent, operation_id_for
from roles.permissions import action_permissions, has_action
from warehouse import branch_adjustments as svc
from warehouse.models import (
    AdjustmentDecision,
    AdjustmentReason,
    AdjustmentRequest,
    AdjustmentRequestLine,
    RequestDecision,
)
from warehouse.views import ERROR, IDEMPOTENCY, AdjustmentLineWriteSerializer

REQUEST_REASONS = [(v, label) for v, label in AdjustmentReason.choices]
STATUSES = [svc.RequestStatus.PENDING, svc.RequestStatus.APPROVED, svc.RequestStatus.REJECTED]


class RequestCreateSerializer(serializers.Serializer[object]):
    branch_id = serializers.IntegerField(min_value=1, required=False)  # Super Admin only; others: own branch
    reason_type = serializers.ChoiceField(choices=REQUEST_REASONS)
    reason = serializers.CharField(max_length=1000)
    reverses_id = serializers.IntegerField(min_value=1, required=False)  # reason_type reversal only
    lines = AdjustmentLineWriteSerializer(many=True, required=False, max_length=200)  # type: ignore[call-arg]


class DecisionWriteSerializer(serializers.Serializer[object]):
    decision = serializers.ChoiceField(choices=RequestDecision.choices)
    note = serializers.CharField(max_length=1000, required=False, allow_blank=True)  # required to reject


class RequestLineSerializer(serializers.ModelSerializer[AdjustmentRequestLine]):
    sku = serializers.CharField(source="item.sku")
    item_name = serializers.CharField(source="item.name")

    class Meta:
        model = AdjustmentRequestLine
        fields = ["id", "item_id", "sku", "item_name", "quantity", "counted_quantity"]


class DecisionSerializer(serializers.ModelSerializer[AdjustmentDecision]):
    decided_by = serializers.CharField(source="decided_by.login_id")
    adjustment_id = serializers.IntegerField(allow_null=True)
    adjustment_reference = serializers.SerializerMethodField()

    class Meta:
        model = AdjustmentDecision
        fields = [
            "decision",
            "note",
            "decided_by",
            "decided_role",
            "decided_at",
            "is_self_approval",
            "adjustment_id",
            "adjustment_reference",
        ]

    def get_adjustment_reference(self, obj: AdjustmentDecision) -> str | None:
        return obj.adjustment.reference if obj.adjustment else None


class RequestSerializer(serializers.ModelSerializer[AdjustmentRequest]):
    branch_id = serializers.IntegerField(source="location_id")
    branch_name = serializers.CharField(source="location.name")
    requested_by = serializers.CharField(source="requested_by.login_id")
    status = serializers.SerializerMethodField()
    reverses_id = serializers.IntegerField(allow_null=True)
    reverses_reference = serializers.SerializerMethodField()
    lines = RequestLineSerializer(many=True)
    decision = serializers.SerializerMethodField()

    class Meta:
        model = AdjustmentRequest
        fields = [
            "id",
            "reference",
            "branch_id",
            "branch_name",
            "reason_type",
            "reason",
            "status",
            "reverses_id",
            "reverses_reference",
            "lines",
            "requested_by",
            "requested_role",
            "created_at",
            "decision",
        ]

    def get_status(self, obj: AdjustmentRequest) -> str:
        return svc.status_of(obj)

    def get_reverses_reference(self, obj: AdjustmentRequest) -> str | None:
        return obj.reverses.reference if obj.reverses else None

    def get_decision(self, obj: AdjustmentRequest) -> dict[str, Any] | None:
        decision = getattr(obj, "decision", None)
        return dict(DecisionSerializer(decision).data) if decision is not None else None


def _either_action(*actions: str) -> list[type[BasePermission]]:
    """The default account checks plus: the user holds at least one of the actions."""
    base = action_permissions(actions[0])[:-1]

    class HasAny(BasePermission):
        def has_permission(self, request: Request, view: Any) -> bool:
            return any(has_action(request.user, a) for a in actions)

    return [*base, HasAny]


class RequestListCreateView(generics.GenericAPIView[AdjustmentRequest]):
    filter_backends = ()
    serializer_class = RequestSerializer
    permission_classes = _either_action("adjustments.request", "adjustments.approve")

    @extend_schema(
        operation_id="branchAdjustmentsList",
        tags=["warehouse"],
        parameters=[OpenApiParameter("status", OpenApiTypes.STR, enum=STATUSES, required=False)],
        responses={200: RequestSerializer(many=True), 401: ERROR, 403: ERROR},
    )
    def get(self, request: Request) -> Response:
        qs = svc.requests_for(cast(User, request.user))
        wanted = request.query_params.get("status")
        if wanted is not None:
            if wanted not in STATUSES:
                raise ApiError(400, "validation_error", "Unknown status.", "status")
            qs = (
                qs.filter(decision__isnull=True)
                if wanted == svc.RequestStatus.PENDING
                else qs.filter(decision__decision=wanted)
            )
        page = self.paginate_queryset(qs.order_by("-id"))
        return self.get_paginated_response(self.get_serializer(page, many=True).data)

    @extend_schema(
        operation_id="branchAdjustmentsCreate",
        tags=["warehouse"],
        parameters=[IDEMPOTENCY],
        request=RequestCreateSerializer,
        responses={201: RequestSerializer, 400: ERROR, 401: ERROR, 403: ERROR, 409: ERROR},
    )
    def post(self, request: Request) -> Response:
        data = RequestCreateSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        operation_id = operation_id_for(request)
        actor = cast(User, request.user)

        def work() -> tuple[int, dict[str, Any]]:
            row = svc.create_request(request._request, actor, data.validated_data, operation_id)
            return 201, dict(RequestSerializer(svc.requests_for(actor).get(pk=row.pk)).data)

        return idempotent(request, work)


class RequestDetailView(APIView):
    permission_classes = _either_action("adjustments.request", "adjustments.approve")

    @extend_schema(
        operation_id="branchAdjustmentsRead",
        tags=["warehouse"],
        parameters=[OpenApiParameter("id", OpenApiTypes.INT, OpenApiParameter.PATH)],
        responses={200: RequestSerializer, 401: ERROR, 403: ERROR, 404: ERROR},
    )
    def get(self, request: Request, id: int) -> Response:
        row = get_object_or_404(svc.requests_for(cast(User, request.user)), pk=id)
        return Response(RequestSerializer(row).data)


class RequestDecisionView(APIView):
    permission_classes = action_permissions("adjustments.approve")

    @extend_schema(
        operation_id="branchAdjustmentsDecide",
        tags=["warehouse"],
        parameters=[OpenApiParameter("id", OpenApiTypes.INT, OpenApiParameter.PATH), IDEMPOTENCY],
        request=DecisionWriteSerializer,
        responses={200: RequestSerializer, 400: ERROR, 401: ERROR, 403: ERROR, 404: ERROR, 409: ERROR},
    )
    def post(self, request: Request, id: int) -> Response:
        data = DecisionWriteSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        operation_id = operation_id_for(request)
        actor = cast(User, request.user)

        def work() -> tuple[int, dict[str, Any]]:
            svc.decide_request(request._request, actor, id, data.validated_data, operation_id)
            return 200, dict(RequestSerializer(svc.requests_for(actor).get(pk=id)).data)

        return idempotent(request, work)

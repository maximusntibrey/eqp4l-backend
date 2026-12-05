"""Dispatch API (B5.2 to B5.4; PERMISSION_TABLE rows 28 to 31).

Reads: SA sees every dispatch; WA those sent from their own warehouse; the central warehouse user those
sent from any warehouse; BA and FS only those to their working branch (404 not_found otherwise, like a
missing id). Waiting (row 30): SA, BA, FS, never WA.
"""

import json
from typing import Any, cast

from django.db.models import F, IntegerField, Q, QuerySet, Sum
from django.db.models.functions import Coalesce
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter, OpenApiResponse, extend_schema
from rest_framework import generics, serializers
from rest_framework.permissions import BasePermission
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.models import User
from accounts.serializers import BranchSerializer, ErrorSerializer
from branches.models import Location, LocationKind
from config.errors import ApiError
from config.idempotency import idempotent, operation_id_for
from inventory.stock_views import visible_location
from roles import constants as c
from roles.permissions import action_permissions
from roles.services import active_role
from transfers import services
from transfers.models import Dispatch, DispatchLine, DispatchResolution, DispatchStatus, ResolutionAction

ERROR = OpenApiResponse(ErrorSerializer)
IDEMPOTENCY = OpenApiParameter("Idempotency-Key", OpenApiTypes.UUID, OpenApiParameter.HEADER, required=True)
ID_PARAM = OpenApiParameter("id", OpenApiTypes.INT, OpenApiParameter.PATH)


class DispatchLineWriteSerializer(serializers.Serializer[object]):
    item_id = serializers.IntegerField(min_value=1)
    quantity = serializers.IntegerField(min_value=1, max_value=1_000_000)


class DispatchCreateSerializer(serializers.Serializer[object]):
    warehouse_id = serializers.IntegerField(min_value=1, required=False)  # only with several warehouses
    destination_id = serializers.IntegerField(min_value=1)
    lines = DispatchLineWriteSerializer(many=True, allow_empty=False)


class AssignmentBranchSerializer(serializers.Serializer[object]):
    destination_id = serializers.IntegerField(min_value=1)
    lines = DispatchLineWriteSerializer(many=True, allow_empty=False, max_length=200)  # type: ignore[call-arg]


class AssignmentCreateSerializer(serializers.Serializer[object]):
    """B13.10: one request, several branches, a quantity per branch and item. All or nothing."""

    warehouse_id = serializers.IntegerField(min_value=1, required=False)  # only with several warehouses
    branches = AssignmentBranchSerializer(many=True, allow_empty=False, max_length=50)  # type: ignore[call-arg]


class TransferCreateSerializer(serializers.Serializer[object]):
    """B13.12: branch to branch, or warehouse to warehouse."""

    origin_id = serializers.IntegerField(min_value=1)
    destination_id = serializers.IntegerField(min_value=1)
    lines = DispatchLineWriteSerializer(many=True, allow_empty=False, max_length=200)  # type: ignore[call-arg]


class ReceiveLineSerializer(serializers.Serializer[object]):
    line_id = serializers.IntegerField(min_value=1)
    qty_received = serializers.IntegerField(min_value=0, max_value=1_000_000)
    qty_accepted = serializers.IntegerField(min_value=0, max_value=1_000_000)
    line_note = serializers.CharField(max_length=500, required=False, allow_blank=True)


class DispatchReceiveSerializer(serializers.Serializer[object]):
    decision = serializers.ChoiceField(choices=["approve_all", "approve_partial", "reject"])
    note = serializers.CharField(max_length=1000, required=False, allow_blank=True)
    reason = serializers.CharField(max_length=1000, required=False, allow_blank=True)
    lines = ReceiveLineSerializer(many=True, required=False)


class DispatchLineSerializer(serializers.ModelSerializer[DispatchLine]):
    sku = serializers.CharField(source="item.sku")
    item_name = serializers.CharField(source="item.name")
    shortfall = serializers.SerializerMethodField()
    line_note = serializers.SerializerMethodField()

    class Meta:
        model = DispatchLine
        fields = [
            "id",
            "item_id",
            "sku",
            "item_name",
            "qty_sent",
            "qty_received",
            "qty_accepted",
            "qty_rejected",
            "shortfall",
            "line_note",
        ]

    def get_shortfall(self, obj: DispatchLine) -> int:
        if (
            obj.qty_accepted is None or obj.dispatch.returned_at is not None
        ):  # a returned rejection leaves none
            return 0
        return obj.qty_sent - obj.qty_accepted

    def get_line_note(self, obj: DispatchLine) -> str | None:
        return obj.line_note or None


class DispatchSerializer(serializers.ModelSerializer[Dispatch]):
    origin = BranchSerializer(source="origin_location")
    destination = BranchSerializer(source="destination_location")
    lines = DispatchLineSerializer(many=True)
    dispatched_by = serializers.CharField(source="dispatched_by.login_id")
    received_by = serializers.SerializerMethodField()
    receive_note = serializers.SerializerMethodField()
    has_open_discrepancy = serializers.SerializerMethodField()

    class Meta:
        model = Dispatch
        fields = [
            "id",
            "reference",
            "origin",
            "destination",
            "status",
            "lines",
            "dispatched_at",
            "dispatched_by",
            "received_at",
            "received_by",
            "receive_note",
            "has_open_discrepancy",
        ]

    def get_received_by(self, obj: Dispatch) -> str | None:
        return obj.received_by.login_id if obj.received_by else None

    def get_receive_note(self, obj: Dispatch) -> str | None:
        return obj.receive_note or None

    def get_has_open_discrepancy(self, obj: Dispatch) -> bool:
        """A shortfall not yet covered by resolutions (Sprint 2 adds the resolving endpoints)."""
        if obj.returned_at is not None:  # B13.1: the rejection returned the stock itself
            return False
        return any(
            ln.qty_accepted is not None
            and ln.qty_sent - ln.qty_accepted > sum(r.quantity for r in ln.resolutions.all())
            for ln in obj.lines.all()
        )


class DispatchQuerySerializer(serializers.Serializer[object]):
    status = serializers.ChoiceField(choices=DispatchStatus.choices, required=False)
    destination_id = serializers.IntegerField(min_value=1, required=False)


class WaitingQuerySerializer(serializers.Serializer[object]):
    branch_id = serializers.IntegerField(min_value=1, required=False)


def scoped_dispatches(request: Request) -> QuerySet[Dispatch]:
    """Dispatches the caller may read (rows 29, 30)."""
    qs = services.dispatch_queryset()
    role = active_role(cast(User, request.user))
    if role == c.SUPER_ADMIN:
        return qs
    if role == c.CENTRAL_WAREHOUSE:
        return qs.filter(origin_location__kind=LocationKind.WAREHOUSE)
    if role == c.WAREHOUSE_ADMIN:
        return qs.filter(origin_location_id=cast(User, request.user).permanent_location_id)
    own = visible_location(request, None)  # BA, FS: 403 without a branch
    if role == c.BRANCH_ADMIN:  # incoming, and the transfers the own branch sent (B13.12)
        return qs.filter(Q(destination_location_id=own) | Q(origin_location_id=own))
    return qs.filter(destination_location_id=own)


class DispatchListCreateView(generics.GenericAPIView[Dispatch]):
    filter_backends = ()
    serializer_class = DispatchSerializer

    def get_permissions(self) -> list[BasePermission]:
        action = "dispatches.view" if self.request.method == "GET" else "dispatches.create"
        return [p() for p in action_permissions(action)]

    @extend_schema(
        operation_id="dispatchesList",
        tags=["dispatches"],
        parameters=[DispatchQuerySerializer],
        responses={200: DispatchSerializer(many=True), 400: ERROR, 401: ERROR, 403: ERROR},
    )
    def get(self, request: Request) -> Response:
        query = DispatchQuerySerializer(data=request.query_params)
        query.is_valid(raise_exception=True)
        params = query.validated_data
        qs = scoped_dispatches(request).order_by("-id")
        if (destination := params.get("destination_id")) is not None:
            if active_role(cast(User, request.user)) in (c.BRANCH_ADMIN, c.FRONT_STAFF):
                visible_location(request, destination)  # another branch is 403 wrong_branch
            qs = qs.filter(destination_location_id=destination)
        if "status" in params:
            qs = qs.filter(status=params["status"])
        page = self.paginate_queryset(qs)
        return self.get_paginated_response(self.get_serializer(page, many=True).data)

    @extend_schema(
        operation_id="dispatchesCreate",
        tags=["dispatches"],
        parameters=[IDEMPOTENCY],
        request=DispatchCreateSerializer,
        responses={201: DispatchSerializer, 400: ERROR, 401: ERROR, 403: ERROR, 409: ERROR},
    )
    def post(self, request: Request) -> Response:
        data = DispatchCreateSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        operation_id = operation_id_for(request)

        def work() -> tuple[int, dict[str, Any]]:
            dispatch = services.create_dispatch(
                request._request, cast(User, request.user), data.validated_data, operation_id
            )
            return 201, dict(DispatchSerializer(services.dispatch_queryset().get(pk=dispatch.pk)).data)

        return idempotent(request, work)


ASSIGNMENT_STATUSES = {
    "pending": [DispatchStatus.IN_TRANSIT],
    "approved": [DispatchStatus.COMPLETED, DispatchStatus.PARTIALLY_RECEIVED],
    "rejected": [DispatchStatus.REJECTED],
}


class AssignmentLineSerializer(serializers.ModelSerializer[DispatchLine]):
    sku = serializers.CharField(source="item.sku")
    item_name = serializers.CharField(source="item.name")
    quantity = serializers.IntegerField(source="qty_sent")
    quantity_accepted = serializers.IntegerField(source="qty_accepted", allow_null=True)
    quantity_rejected = serializers.IntegerField(source="qty_rejected", allow_null=True)

    class Meta:
        model = DispatchLine
        fields = ["id", "item_id", "sku", "item_name", "quantity", "quantity_accepted", "quantity_rejected"]


class AssignmentSerializer(serializers.ModelSerializer[Dispatch]):
    """One assignment of warehouse stock to a branch (B14.8, CR7): a dispatch from a warehouse to a branch,
    with its status in the assignment words (pending, approved, rejected), quantities, who assigned, who
    decided and why. A rejection shows as returned to the warehouse's unassigned stock."""

    status = serializers.SerializerMethodField()
    partial = serializers.SerializerMethodField()  # type: ignore[assignment]
    warehouse = BranchSerializer(source="origin_location")
    branch = BranchSerializer(source="destination_location")
    lines = AssignmentLineSerializer(many=True)
    assigned_by = serializers.CharField(source="dispatched_by.login_id")
    assigned_at = serializers.DateTimeField(source="dispatched_at")
    decided_by = serializers.SerializerMethodField()
    decided_at = serializers.DateTimeField(source="received_at", allow_null=True)
    decision_note = serializers.SerializerMethodField()
    returned_to_unassigned = serializers.SerializerMethodField()

    class Meta:
        model = Dispatch
        fields = [
            "id",
            "reference",
            "status",
            "partial",
            "warehouse",
            "branch",
            "lines",
            "assigned_by",
            "assigned_at",
            "decided_by",
            "decided_at",
            "decision_note",
            "returned_to_unassigned",
        ]

    def get_status(self, obj: Dispatch) -> str:
        return next(name for name, states in ASSIGNMENT_STATUSES.items() if obj.status in states)

    def get_partial(self, obj: Dispatch) -> bool:
        return obj.status == DispatchStatus.PARTIALLY_RECEIVED

    def get_decided_by(self, obj: Dispatch) -> str | None:
        return obj.received_by.login_id if obj.received_by else None

    def get_decision_note(self, obj: Dispatch) -> str | None:
        return obj.receive_note or None

    def get_returned_to_unassigned(self, obj: Dispatch) -> bool:
        return obj.returned_at is not None


class AssignmentQuerySerializer(serializers.Serializer[object]):
    status = serializers.ChoiceField(choices=list(ASSIGNMENT_STATUSES), required=False)
    branch_id = serializers.IntegerField(min_value=1, required=False)
    warehouse_id = serializers.IntegerField(min_value=1, required=False)


def scoped_assignments(request: Request) -> QuerySet[Dispatch]:
    """Assignments the caller may read (M6): SA every one, a Warehouse Admin those of the own warehouse, the
    central warehouse user those of every warehouse, a Branch Admin only those to the own branch."""
    qs = services.dispatch_queryset().filter(
        origin_location__kind=LocationKind.WAREHOUSE, destination_location__kind=LocationKind.BRANCH
    )
    user = cast(User, request.user)
    role = active_role(user)
    if role == c.WAREHOUSE_ADMIN:
        return qs.filter(origin_location_id=user.permanent_location_id)
    if role == c.BRANCH_ADMIN:
        return qs.filter(destination_location_id=visible_location(request, None))
    return qs


class AssignmentListCreateView(generics.GenericAPIView[Dispatch]):
    """GET lists assignments (SA, WA, central warehouse, and the Branch Admin's incoming ones); POST assigns
    warehouse stock to several branches in one atomic action (B13.10; M9)."""

    filter_backends = ()
    serializer_class = AssignmentSerializer

    def get_permissions(self) -> list[BasePermission]:
        action = "warehouse.view" if self.request.method == "GET" else "dispatches.create"
        return [p() for p in action_permissions(action)]  # POST: SA, WA (own warehouse), central; BA, FS 403

    @extend_schema(
        operation_id="assignmentsList",
        tags=["dispatches"],
        parameters=[AssignmentQuerySerializer],
        responses={200: AssignmentSerializer(many=True), 400: ERROR, 401: ERROR, 403: ERROR},
    )
    def get(self, request: Request) -> Response:
        query = AssignmentQuerySerializer(data=request.query_params)
        query.is_valid(raise_exception=True)
        params = query.validated_data
        qs = scoped_assignments(request).order_by("-id")
        role = active_role(cast(User, request.user))
        if "branch_id" in params:
            if role == c.BRANCH_ADMIN:
                visible_location(request, params["branch_id"])  # another branch is 403 wrong_branch
            qs = qs.filter(destination_location_id=params["branch_id"])
        if "warehouse_id" in params:
            own_warehouse = cast(User, request.user).permanent_location_id
            if role == c.WAREHOUSE_ADMIN and params["warehouse_id"] != own_warehouse:
                raise ApiError(403, "wrong_branch", "You can only see your own warehouse's assignments.")
            qs = qs.filter(origin_location_id=params["warehouse_id"])
        if "status" in params:
            qs = qs.filter(status__in=ASSIGNMENT_STATUSES[params["status"]])
        page = self.paginate_queryset(qs)
        return self.get_paginated_response(self.get_serializer(page, many=True).data)

    @extend_schema(
        operation_id="assignmentsCreate",
        tags=["dispatches"],
        parameters=[IDEMPOTENCY],
        request=AssignmentCreateSerializer,
        responses={201: DispatchSerializer(many=True), 400: ERROR, 401: ERROR, 403: ERROR, 409: ERROR},
    )
    def post(self, request: Request) -> Response:
        data = AssignmentCreateSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        operation_id = operation_id_for(request)

        def work() -> tuple[int, Any]:
            made = services.assign_to_branches(
                request._request, cast(User, request.user), data.validated_data, operation_id
            )
            rows = services.dispatch_queryset().filter(pk__in=[d.pk for d in made]).order_by("id")
            return 201, DispatchSerializer(rows, many=True).data

        return idempotent(request, work)


class TransferCreateView(APIView):
    """POST /transfers/: branch to branch (SA, or BA for own stock) or warehouse to warehouse (SA)."""

    permission_classes = action_permissions("transfers.branch_to_branch")

    @extend_schema(
        operation_id="transfersCreate",
        tags=["dispatches"],
        parameters=[IDEMPOTENCY],
        request=TransferCreateSerializer,
        responses={201: DispatchSerializer, 400: ERROR, 401: ERROR, 403: ERROR, 409: ERROR},
    )
    def post(self, request: Request) -> Response:
        data = TransferCreateSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        operation_id = operation_id_for(request)

        def work() -> tuple[int, dict[str, Any]]:
            dispatch = services.create_transfer(
                request._request, cast(User, request.user), data.validated_data, operation_id
            )
            return 201, dict(DispatchSerializer(services.dispatch_queryset().get(pk=dispatch.pk)).data)

        return idempotent(request, work)


class DispatchWaitingView(generics.GenericAPIView[Dispatch]):
    filter_backends = ()
    serializer_class = DispatchSerializer
    permission_classes = action_permissions("dispatches.waiting")

    @extend_schema(
        operation_id="dispatchesWaiting",
        tags=["dispatches"],
        parameters=[WaitingQuerySerializer],
        responses={200: DispatchSerializer(many=True), 400: ERROR, 401: ERROR, 403: ERROR},
    )
    def get(self, request: Request) -> Response:
        query = WaitingQuerySerializer(data=request.query_params)
        query.is_valid(raise_exception=True)
        branch_id = query.validated_data.get("branch_id")
        if active_role(cast(User, request.user)) == c.SUPER_ADMIN:
            if branch_id is None:
                raise ApiError(400, "validation_error", "Choose a branch.", "branch_id")
            if not Location.objects.filter(pk=branch_id, kind=LocationKind.BRANCH).exists():
                raise ApiError(400, "validation_error", "This branch does not exist.", "branch_id")
            branch = branch_id
        else:
            branch = cast(int, visible_location(request, branch_id))  # own branch; another one is 403
        qs = (
            services.dispatch_queryset()
            .filter(destination_location_id=branch, status=DispatchStatus.IN_TRANSIT)
            .order_by("id")
        )
        page = self.paginate_queryset(qs)
        return self.get_paginated_response(self.get_serializer(page, many=True).data)


class DispatchDetailView(APIView):
    permission_classes = action_permissions("dispatches.view")

    @extend_schema(
        operation_id="dispatchesRead",
        tags=["dispatches"],
        parameters=[ID_PARAM],
        responses={200: DispatchSerializer, 401: ERROR, 403: ERROR, 404: ERROR},
    )
    def get(self, request: Request, id: int) -> Response:
        dispatch = scoped_dispatches(request).filter(pk=id).first()
        if dispatch is None:  # out of scope looks like a missing id: no leak (OQ-30)
            raise ApiError(404, "not_found", "Not found.")
        return Response(DispatchSerializer(dispatch).data)


class DispatchReceiveView(APIView):
    permission_classes = action_permissions("dispatches.receive")

    @extend_schema(
        operation_id="dispatchesReceive",
        tags=["dispatches"],
        parameters=[ID_PARAM, IDEMPOTENCY],
        request=DispatchReceiveSerializer,
        responses={200: DispatchSerializer, 400: ERROR, 401: ERROR, 403: ERROR, 404: ERROR, 409: ERROR},
    )
    def post(self, request: Request, id: int) -> Response:
        data = DispatchReceiveSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        operation_id = operation_id_for(request)

        def work() -> tuple[int, dict[str, Any]]:
            dispatch = services.receive_dispatch(
                request._request, cast(User, request.user), id, data.validated_data, operation_id
            )
            return 200, dict(DispatchSerializer(services.dispatch_queryset().get(pk=dispatch.pk)).data)

        return idempotent(request, work)


class ResolutionSerializer(serializers.ModelSerializer[DispatchResolution]):
    resolved_by = serializers.CharField(source="resolved_by.login_id")

    class Meta:
        model = DispatchResolution
        fields = [
            "reference",
            "action",
            "quantity",
            "note",
            "resolved_by",
            "resolved_role",
            "resolved_at",
            "is_self_approval",
        ]


class ShortfallSerializer(serializers.ModelSerializer[DispatchLine]):
    """One received dispatch line that came up short. `id` is the dispatch line id. Quantities only."""

    dispatch_id = serializers.IntegerField()
    dispatch_reference = serializers.CharField(source="dispatch.reference")
    origin = BranchSerializer(source="dispatch.origin_location")
    destination = BranchSerializer(source="dispatch.destination_location")
    sku = serializers.CharField(source="item.sku")
    item_name = serializers.CharField(source="item.name")
    shortfall = serializers.SerializerMethodField()
    resolved_quantity = serializers.SerializerMethodField()
    remaining = serializers.SerializerMethodField()
    status = serializers.SerializerMethodField()
    received_at = serializers.DateTimeField(source="dispatch.received_at")
    resolutions = ResolutionSerializer(many=True)

    class Meta:
        model = DispatchLine
        fields = [
            "id",
            "dispatch_id",
            "dispatch_reference",
            "origin",
            "destination",
            "item_id",
            "sku",
            "item_name",
            "qty_sent",
            "qty_accepted",
            "shortfall",
            "resolved_quantity",
            "remaining",
            "status",
            "received_at",
            "resolutions",
        ]

    def get_shortfall(self, obj: DispatchLine) -> int:
        return obj.qty_sent - cast(int, obj.qty_accepted)

    def get_resolved_quantity(self, obj: DispatchLine) -> int:
        return sum(r.quantity for r in obj.resolutions.all())

    def get_remaining(self, obj: DispatchLine) -> int:
        return self.get_shortfall(obj) - self.get_resolved_quantity(obj)

    def get_status(self, obj: DispatchLine) -> str:
        return "open" if self.get_remaining(obj) > 0 else "resolved"


class ShortfallQuerySerializer(serializers.Serializer[object]):
    status = serializers.ChoiceField(choices=["open", "resolved"], required=False)
    dispatch_id = serializers.IntegerField(min_value=1, required=False)


class ShortfallResolveSerializer(serializers.Serializer[object]):
    resolution = serializers.ChoiceField(choices=ResolutionAction.choices)
    quantity = serializers.IntegerField(min_value=1, max_value=1_000_000)
    note = serializers.CharField(max_length=1000)  # blank is refused by the field; whitespace by the service


class ShortfallListView(generics.GenericAPIView[DispatchLine]):
    filter_backends = ()
    serializer_class = ShortfallSerializer
    permission_classes = action_permissions("shortfalls.resolve")

    @extend_schema(
        operation_id="shortfallsList",
        tags=["shortfalls"],
        parameters=[ShortfallQuerySerializer],
        responses={200: ShortfallSerializer(many=True), 400: ERROR, 401: ERROR, 403: ERROR},
    )
    def get(self, request: Request) -> Response:
        query = ShortfallQuerySerializer(data=request.query_params)
        query.is_valid(raise_exception=True)
        params = query.validated_data
        qs = services.shortfall_lines(cast(User, request.user), request._request.session).order_by("-id")
        if "dispatch_id" in params:
            qs = qs.filter(dispatch_id=params["dispatch_id"])
        # Open means some quantity is still unresolved; computed from the append-only resolution rows.
        qs = qs.annotate(
            resolved_total=Coalesce(Sum("resolutions__quantity"), 0, output_field=IntegerField())
        )
        if params.get("status") == "open":
            qs = qs.filter(resolved_total__lt=F("qty_sent") - F("qty_accepted"))
        elif params.get("status") == "resolved":
            qs = qs.filter(resolved_total__gte=F("qty_sent") - F("qty_accepted"))
        page = self.paginate_queryset(qs)
        return self.get_paginated_response(self.get_serializer(page, many=True).data)


class ShortfallResolveView(APIView):
    permission_classes = action_permissions("shortfalls.resolve")

    @extend_schema(
        operation_id="shortfallsResolve",
        tags=["shortfalls"],
        parameters=[ID_PARAM, IDEMPOTENCY],
        request=ShortfallResolveSerializer,
        responses={
            200: ShortfallSerializer,
            400: ERROR,
            401: ERROR,
            403: ERROR,
            404: ERROR,
            409: ERROR,
        },
    )
    def post(self, request: Request, id: int) -> Response:
        data = ShortfallResolveSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        operation_id = operation_id_for(request)

        def work() -> tuple[int, dict[str, Any]]:
            line = services.resolve_shortfall(
                request._request, cast(User, request.user), id, data.validated_data, operation_id
            )
            actor = cast(User, request.user)
            fresh = services.shortfall_lines(actor, request._request.session).get(pk=line.pk)
            return 200, json.loads(json.dumps(ShortfallSerializer(fresh).data, default=str))

        return idempotent(request, work)

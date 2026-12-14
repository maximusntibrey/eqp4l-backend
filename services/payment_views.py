"""Customer payment endpoints (BSV1.5): the ledger, record, reverse, and the two PDF receipts."""

from typing import Any, cast

from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiResponse, extend_schema
from rest_framework import generics, serializers
from rest_framework.permissions import BasePermission
from rest_framework.request import Request
from rest_framework.response import Response

from accounts.models import User
from accounts.serializers import ErrorSerializer
from audit.services import record_event
from config.errors import ApiError
from config.idempotency import idempotent, operation_id_for
from inventory.views import IDEMPOTENCY
from reports.files import file_response
from roles.services import active_role
from services import documents, jobs, payments
from services.flag import get_settings, service_permissions
from services.models import PaymentKind, ServiceJob, ServicePayment

ERROR = ErrorSerializer
PAYMENT_ERRORS = {400: ERROR, 401: ERROR, 403: ERROR, 404: ERROR, 409: ERROR}


class PaymentInputSerializer(serializers.Serializer[object]):
    kind = serializers.ChoiceField(choices=PaymentKind.choices)
    payment_method = serializers.CharField(max_length=30)  # a configurable code, checked in the service
    amount = serializers.DecimalField(max_digits=12, decimal_places=2, min_value=0)
    reference = serializers.CharField(max_length=80, required=False, allow_blank=True, default="")
    reason = serializers.CharField(max_length=300, required=False, allow_blank=True, default="")


class PaymentReverseSerializer(serializers.Serializer[object]):
    reason = serializers.CharField(max_length=300)


class PaymentSerializer(serializers.Serializer[Any]):
    id = serializers.IntegerField()
    job_id = serializers.IntegerField()
    receipt_number = serializers.CharField()
    kind = serializers.ChoiceField(choices=PaymentKind.choices)
    entry = serializers.SerializerMethodField()
    payment_method = serializers.CharField(source="method.code")
    amount = serializers.DecimalField(max_digits=12, decimal_places=2)
    signed_amount = serializers.SerializerMethodField()
    reference = serializers.CharField(allow_blank=True)
    reason = serializers.CharField(allow_blank=True)
    received_by_name = serializers.CharField(source="received_by.full_name")
    received_at = serializers.DateTimeField()
    reverses_receipt_number = serializers.SerializerMethodField()
    reversed = serializers.SerializerMethodField()

    def get_entry(self, obj: ServicePayment) -> str:
        if payments.is_reversal(obj):
            return "reversal"
        return "refund" if obj.kind == PaymentKind.REFUND else "payment"

    def get_signed_amount(self, obj: ServicePayment) -> str:
        return str(payments.signed(obj))

    def get_reverses_receipt_number(self, obj: ServicePayment) -> str | None:
        return obj.reversed_of.receipt_number if obj.reversed_of is not None else None

    def get_reversed(self, obj: ServicePayment) -> bool:
        return hasattr(obj, "reversal")


class PaymentSummarySerializer(serializers.Serializer[Any]):
    charge = serializers.CharField()
    paid_total = serializers.CharField()
    balance = serializers.CharField()
    deposit_required = serializers.CharField()


class PaymentWithSummarySerializer(PaymentSerializer):
    summary = PaymentSummarySerializer()


def _job(user: User, session: Any, job_id: int) -> ServiceJob:
    job = jobs.job_queryset(user, session).filter(pk=job_id).first()
    if job is None:
        raise ApiError(404, "not_found", "No such job.")
    return job


def _fresh(payment: ServicePayment) -> dict[str, Any]:
    row = ServicePayment.objects.select_related(
        "method", "received_by", "reversed_of", "reversal", "job"
    ).get(pk=payment.pk)
    body = dict(PaymentSerializer(row).data)
    body["summary"] = payments.summary(row.job)
    return body


class PaymentListView(generics.GenericAPIView[Any]):
    queryset = ServicePayment.objects.none()
    serializer_class = PaymentSerializer
    filter_backends = ()

    def get_permissions(self) -> list[BasePermission]:
        action = "services.view" if self.request.method == "GET" else "services.manage"
        return [p() for p in service_permissions(action)]

    @extend_schema(
        operation_id="serviceJobPaymentsList",
        tags=["services"],
        responses={200: PaymentSerializer(many=True), 401: ERROR, 403: ERROR, 404: ERROR},
    )
    def get(self, request: Request, id: int) -> Response:
        user = cast(User, request.user)
        job = _job(user, request.session, id)
        qs = (
            job.payments.select_related("method", "received_by", "reversed_of")
            .select_related("reversal")
            .order_by("id")
        )
        page = self.paginate_queryset(qs) or []
        data = PaymentSerializer(page, many=True).data
        response = self.get_paginated_response(data)
        response.data["summary"] = payments.summary(job)
        return response

    @extend_schema(
        operation_id="serviceJobPaymentRecord",
        tags=["services"],
        request=PaymentInputSerializer,
        parameters=[IDEMPOTENCY],
        responses={201: PaymentWithSummarySerializer, **PAYMENT_ERRORS},
    )
    def post(self, request: Request, id: int) -> Response:
        user = cast(User, request.user)
        serializer = PaymentInputSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        operation_id = operation_id_for(request)

        def work() -> tuple[int, Any]:
            payment = payments.record_payment(
                request._request,
                user,
                request.session,
                id,
                kind=data["kind"],
                method_code=data["payment_method"],
                amount=data["amount"],
                reference=data["reference"],
                reason=data["reason"],
                operation_id=operation_id,
            )
            return 201, _fresh(payment)

        return idempotent(request, work)


class PaymentReverseView(generics.GenericAPIView[Any]):
    queryset = ServicePayment.objects.none()
    serializer_class = PaymentSerializer

    def get_permissions(self) -> list[BasePermission]:
        return [p() for p in service_permissions("services.manage")]

    @extend_schema(
        operation_id="serviceJobPaymentReverse",
        tags=["services"],
        request=PaymentReverseSerializer,
        parameters=[IDEMPOTENCY],
        responses={201: PaymentWithSummarySerializer, **PAYMENT_ERRORS},
    )
    def post(self, request: Request, id: int, payment_id: int) -> Response:
        user = cast(User, request.user)
        serializer = PaymentReverseSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        reason = str(serializer.validated_data["reason"])
        operation_id = operation_id_for(request)

        def work() -> tuple[int, Any]:
            payment = payments.reverse_payment(
                request._request,
                user,
                request.session,
                id,
                payment_id,
                reason=reason,
                operation_id=operation_id,
            )
            return 201, _fresh(payment)

        return idempotent(request, work)


def _audit_download(request: Request, job: ServiceJob, ref: str, what: str) -> None:
    user = cast(User, request.user)
    record_event(
        "service_receipt_downloaded",
        request=request._request,
        actor=user,
        actor_role=active_role(user) or "",
        location=job.location,
        target_type="service_job",
        target_ref=job.reference,
        after={"document": what, "number": ref},
    )


class PaymentReceiptView(generics.GenericAPIView[Any]):
    queryset = ServicePayment.objects.none()
    serializer_class = PaymentSerializer

    def get_permissions(self) -> list[BasePermission]:
        return [p() for p in service_permissions("services.view")]

    @extend_schema(
        operation_id="serviceJobPaymentReceipt",
        tags=["services"],
        responses={
            200: OpenApiResponse(description="The receipt as a PDF file.", response=OpenApiTypes.BINARY),
            401: ERROR,
            403: ERROR,
            404: ERROR,
        },
    )
    def get(self, request: Request, id: int, payment_id: int) -> Any:
        user = cast(User, request.user)
        job = _job(user, request.session, id)
        payment = (
            ServicePayment.objects.select_related("method", "received_by", "reversed_of")
            .filter(pk=payment_id, job=job)
            .first()
        )
        if payment is None:
            raise ApiError(404, "not_found", "No such payment on this job.")
        snapshot = payment.snapshot or payments.rebuild_snapshot(payment)
        content = documents.payment_receipt_pdf(snapshot)
        _audit_download(request, job, payment.receipt_number, "payment_receipt")
        return file_response(content, "pdf", f"{payment.receipt_number}.pdf")


class IntakeReceiptView(generics.GenericAPIView[Any]):
    queryset = ServiceJob.objects.none()
    serializer_class = PaymentSerializer

    def get_permissions(self) -> list[BasePermission]:
        return [p() for p in service_permissions("services.view")]

    @extend_schema(
        operation_id="serviceJobIntakeReceipt",
        tags=["services"],
        responses={
            200: OpenApiResponse(
                description="The intake receipt as a PDF file.", response=OpenApiTypes.BINARY
            ),
            401: ERROR,
            403: ERROR,
            404: ERROR,
        },
    )
    def get(self, request: Request, id: int) -> Any:
        user = cast(User, request.user)
        job = _job(user, request.session, id)
        snapshot = documents.intake_snapshot(job, get_settings().abandoned_days)
        content = documents.intake_receipt_pdf(snapshot)
        _audit_download(request, job, job.reference, "intake_receipt")
        return file_response(content, "pdf", f"{job.reference}-intake.pdf")

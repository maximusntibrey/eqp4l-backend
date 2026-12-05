from decimal import Decimal
from typing import Any, cast

from django.db.models import Q
from django.shortcuts import get_object_or_404
from drf_spectacular.utils import extend_schema
from rest_framework import generics
from rest_framework.pagination import LimitOffsetPagination
from rest_framework.request import Request
from rest_framework.response import Response

from accounts.models import User
from config.errors import ApiError
from config.idempotency import idempotent
from customers.models import Customer
from customers.serializers import (
    CustomerSerializer,
    CustomerUpdateSerializer,
)
from customers.services import update_customer
from inventory.services import money
from inventory.views import IDEMPOTENCY
from roles.permissions import action_permissions, has_action, working_location_id
from roles.services import active_role
from sales.models import SaleStatus


class CustomerLimitOffsetPagination(LimitOffsetPagination):
    """Same ceiling as the other list pages (StandardPagination.max_page_size)."""

    default_limit = 25
    max_limit = 100


def customer_queryset_for_user(user: User, session: Any) -> Any:
    qs = Customer.objects.all()
    role = active_role(user)
    if role in ("super_admin", "warehouse_admin"):
        return qs
    # BA and FS see only customers with at least one sale (any status) at their own active branch
    location_id = working_location_id(user, session)
    if location_id is None:
        return Customer.objects.none()
    return qs.filter(sales__location_id=location_id).distinct()


class CustomerListView(generics.GenericAPIView[Customer]):
    permission_classes = action_permissions("customers.view")
    serializer_class = CustomerSerializer

    @extend_schema(operation_id="customerList", tags=["customers"])
    def get(self, request: Request) -> Response:
        user = cast(User, request.user)
        qs = customer_queryset_for_user(user, request.session).order_by("-created_at")
        raw_search = request.query_params.get("search", "")
        search = (raw_search[0] if isinstance(raw_search, list) else raw_search).strip()
        if search:
            qs = qs.filter(Q(name__icontains=search) | Q(phone__icontains=search))

        paginator = CustomerLimitOffsetPagination()
        page: Any = paginator.paginate_queryset(qs, request, view=self)
        serializer = CustomerSerializer(page, many=True)
        return paginator.get_paginated_response(serializer.data)


class CustomerDetailView(generics.GenericAPIView[Customer]):
    permission_classes = action_permissions("customers.view")
    serializer_class = CustomerSerializer

    @extend_schema(operation_id="customerRetrieve", tags=["customers"])
    def get(self, request: Request, id: int) -> Response:
        user = cast(User, request.user)
        qs = customer_queryset_for_user(user, request.session)
        customer = get_object_or_404(qs, pk=id)
        return Response(CustomerSerializer(customer).data)

    @extend_schema(
        operation_id="customerUpdate",
        tags=["customers"],
        request=CustomerUpdateSerializer,
        parameters=[IDEMPOTENCY],
    )
    def patch(self, request: Request, id: int) -> Response:
        user = cast(User, request.user)
        # customers.edit is restricted to SA and WA
        if not has_action(user, "customers.edit"):
            raise ApiError(403, "permission_denied", "Your role is not allowed to edit customers.")

        serializer = CustomerUpdateSerializer(data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        changes = cast(dict[str, str], serializer.validated_data)

        def work() -> tuple[int, Any]:
            customer = update_customer(request._request, user, id, changes)
            return 200, CustomerSerializer(customer).data

        return idempotent(request, work)


class CustomerSalesHistoryView(generics.GenericAPIView[Customer]):
    permission_classes = action_permissions("customers.view")
    serializer_class = CustomerSerializer

    @extend_schema(operation_id="customerSalesHistory", tags=["customers"])
    def get(self, request: Request, id: int) -> Response:
        user = cast(User, request.user)
        qs = customer_queryset_for_user(user, request.session)
        customer = get_object_or_404(qs, pk=id)

        sales_qs = customer.sales.select_related("location", "staff", "payment_method").prefetch_related(
            "lines__item"
        )
        role = active_role(user)
        if role in ("branch_admin", "front_staff"):
            location_id = working_location_id(user, request.session)
            sales_qs = sales_qs.filter(location_id=location_id)

        sales_qs = sales_qs.order_by("-sold_at")

        # Compute summary
        completed_sales = [s for s in sales_qs if s.status == SaleStatus.COMPLETED]
        sales_count = len(completed_sales)
        lifetime_spend = sum((s.total for s in completed_sales), start=Decimal("0.00"))
        average_sale = (lifetime_spend / sales_count) if sales_count > 0 else Decimal("0.00")

        dates = [s.sold_at for s in completed_sales]
        first_purchase = min(dates) if dates else None
        last_purchase = max(dates) if dates else None
        branches_used = sorted({s.location.name for s in completed_sales})

        summary = {
            "sales_count": sales_count,
            "lifetime_spend": money(lifetime_spend),
            "average_sale": money(average_sale),
            "first_purchase_at": first_purchase,
            "last_purchase_at": last_purchase,
            "branches_used": branches_used,
        }

        sales_data = []
        for sale in sales_qs:
            lines = []
            for line in sale.lines.all():
                lines.append(
                    {
                        "item_id": line.item_id,
                        "sku": line.item.sku,
                        "item_name": line.item.name,
                        "quantity": line.quantity,
                        "unit_price": money(line.unit_price),
                        "line_total": money(line.line_total),
                    }
                )
            sales_data.append(
                {
                    "id": sale.id,
                    "reference": sale.reference,
                    "branch_name": sale.location.name,
                    "status": sale.status,
                    "total": money(sale.total),
                    "sold_at": sale.sold_at,
                    "payment_method": sale.payment_method.code,
                    "lines": lines,
                }
            )

        return Response(
            {
                "customer": CustomerSerializer(customer).data,
                "summary": summary,
                "sales": sales_data,
            }
        )

"""Cart endpoints (BST2.2), under `/api/v1/shop/`.

A signed-in customer (`Authorization: Customer <token>`) has one server-side cart. A visitor who has not
signed
in gets a guest cart: `POST /shop/guest-carts/` returns a secret token, sent afterwards as `X-Guest-Cart`. At
sign-in the guest cart is merged (`guest_cart_token` on the verify step, or `POST /shop/cart/merge/`).
Every answer is the cart re-validated against the live catalogue (price, availability, published or not).
"""

from typing import Any, cast

from django.db import transaction
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import generics, serializers
from rest_framework.permissions import AllowAny
from rest_framework.request import Request
from rest_framework.response import Response

from accounts.serializers import ErrorSerializer
from config.errors import ApiError
from shop_accounts import cart as carts
from shop_accounts.auth import (
    ShopAccountThrottle,
    ShopCustomerAuthentication,
    ShopGuestCartThrottle,
)
from shop_accounts.models import ShopCart, ShopCustomer

ERROR = ErrorSerializer
GUEST = OpenApiParameter(
    "X-Guest-Cart",
    str,
    OpenApiParameter.HEADER,
    required=False,
    description="Guest cart token (when not signed in).",
)


class ShopCartLineSerializer(serializers.Serializer[object]):
    item_id = serializers.IntegerField()
    sku = serializers.CharField()
    name = serializers.CharField()
    image_url = serializers.CharField(allow_null=True)
    quantity = serializers.IntegerField()
    unit_price = serializers.CharField(allow_null=True)
    line_total = serializers.CharField(allow_null=True)
    availability = serializers.ChoiceField(choices=["in_stock", "few", "out_of_stock"], allow_null=True)
    issues = serializers.ListField(child=serializers.CharField())


class ShopPickupBranchSerializer(serializers.Serializer[object]):
    id = serializers.IntegerField()
    name = serializers.CharField()


class ShopCartSerializer(serializers.Serializer[object]):
    pickup_branch = ShopPickupBranchSerializer(allow_null=True)
    currency = serializers.CharField()
    lines = ShopCartLineSerializer(many=True)
    line_count = serializers.IntegerField()
    subtotal = serializers.CharField()
    issues = serializers.ListField(child=serializers.CharField())
    can_checkout = serializers.BooleanField()


class ShopGuestCartCreatedSerializer(serializers.Serializer[object]):
    token = serializers.CharField()
    cart = ShopCartSerializer()


class ShopPickupSerializer(serializers.Serializer[object]):
    pickup_branch_id = serializers.IntegerField(min_value=1, allow_null=True)


class ShopQuantitySerializer(serializers.Serializer[object]):
    quantity = serializers.IntegerField()  # range checked in the service (400 on `quantity`)


class ShopMergeSerializer(serializers.Serializer[object]):
    guest_cart_token = serializers.CharField(max_length=64, allow_blank=True)


class _CartView(generics.GenericAPIView[Any]):
    authentication_classes = [ShopCustomerAuthentication]
    permission_classes = [AllowAny]
    throttle_classes = [ShopAccountThrottle]
    filter_backends = ()
    pagination_class = None

    def customer(self, request: Request) -> ShopCustomer | None:
        return request.user if isinstance(request.user, ShopCustomer) else None

    def guest_token(self, request: Request) -> str:
        return request.headers.get(carts.GUEST_HEADER, "").strip()[:64]

    def locked_cart(self, request: Request, *, create: bool) -> ShopCart | None:
        """The caller's cart under a row lock (call inside `transaction.atomic`): the customer's, else the
        guest
        cart named by the header. Neither: 401."""
        me = self.customer(request)
        if me is not None:
            return carts.customer_cart(me, create=create)
        token = self.guest_token(request)
        if not token:
            raise ApiError(401, "not_authenticated", "Sign in or start a guest cart first.")
        cart = carts.guest_cart(token)
        if cart is None:
            raise ApiError(404, "not_found", "No such cart.")
        return cart

    def body(self, request: Request, cart: ShopCart | None) -> Response:
        return Response(carts.view(cart))


class GuestCartCreateView(_CartView):
    throttle_classes = [ShopGuestCartThrottle]
    authentication_classes: list[Any] = []

    @extend_schema(
        operation_id="shopGuestCartCreate",
        tags=["shop"],
        auth=[],
        request=None,
        responses={201: ShopGuestCartCreatedSerializer, 429: ERROR},
    )
    def post(self, request: Request) -> Response:
        cart, token = carts.create_guest_cart()
        return Response({"token": token, "cart": carts.view(cart)}, status=201)


class CartView(_CartView):
    serializer_class = ShopCartSerializer

    @extend_schema(
        operation_id="shopCartRetrieve",
        tags=["shop"],
        parameters=[GUEST],
        responses={200: ShopCartSerializer, 401: ERROR, 404: ERROR},
    )
    def get(self, request: Request) -> Response:
        me = self.customer(request)
        if me is None and not self.guest_token(request):
            raise ApiError(401, "not_authenticated", "Sign in or start a guest cart first.")
        cart = (
            ShopCart.objects.filter(customer=me).first()
            if me is not None
            else ShopCart.objects.filter(guest_token_hash=carts.hash_token(self.guest_token(request))).first()
        )
        if cart is None and me is None:
            raise ApiError(404, "not_found", "No such cart.")
        return self.body(request, cart)

    @extend_schema(
        operation_id="shopCartSetPickup",
        tags=["shop"],
        parameters=[GUEST],
        request=ShopPickupSerializer,
        responses={200: ShopCartSerializer, 400: ERROR, 401: ERROR, 404: ERROR},
    )
    def patch(self, request: Request) -> Response:
        data = ShopPickupSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        with transaction.atomic():
            cart = cast(ShopCart, self.locked_cart(request, create=True))
            carts.set_pickup(cart, data.validated_data["pickup_branch_id"])
            return self.body(request, cart)

    @extend_schema(
        operation_id="shopCartClear",
        tags=["shop"],
        parameters=[GUEST],
        responses={200: ShopCartSerializer, 401: ERROR, 404: ERROR},
    )
    def delete(self, request: Request) -> Response:
        with transaction.atomic():
            cart = self.locked_cart(request, create=False)
            if cart is not None:
                carts.clear(cart)
            return self.body(request, cart)


class CartLineView(_CartView):
    serializer_class = ShopCartSerializer

    @extend_schema(
        operation_id="shopCartSetLine",
        tags=["shop"],
        parameters=[GUEST],
        request=ShopQuantitySerializer,
        responses={200: ShopCartSerializer, 400: ERROR, 401: ERROR, 404: ERROR, 409: ERROR},
    )
    def put(self, request: Request, item_id: int) -> Response:
        data = ShopQuantitySerializer(data=request.data)
        data.is_valid(raise_exception=True)
        with transaction.atomic():
            cart = cast(ShopCart, self.locked_cart(request, create=True))
            carts.set_quantity(cart, item_id, data.validated_data["quantity"])
            return self.body(request, cart)

    @extend_schema(
        operation_id="shopCartRemoveLine",
        tags=["shop"],
        parameters=[GUEST],
        responses={200: ShopCartSerializer, 401: ERROR, 404: ERROR},
    )
    def delete(self, request: Request, item_id: int) -> Response:
        with transaction.atomic():
            cart = self.locked_cart(request, create=False)
            if cart is not None:
                carts.remove_line(cart, item_id)
            return self.body(request, cart)


class CartMergeView(_CartView):
    @extend_schema(
        operation_id="shopCartMerge",
        tags=["shop"],
        request=ShopMergeSerializer,
        responses={200: ShopCartSerializer, 400: ERROR, 401: ERROR},
    )
    def post(self, request: Request) -> Response:
        me = self.customer(request)
        if me is None:
            raise ApiError(401, "not_authenticated", "Sign in first.")
        data = ShopMergeSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        return Response(carts.merge_guest_cart(me, data.validated_data["guest_cart_token"]))

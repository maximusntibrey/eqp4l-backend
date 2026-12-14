"""Customer account endpoints (BST2.1), under `/api/v1/shop/`.

Separate from staff auth: these views use only `ShopCustomerAuthentication` (an `Authorization: Customer
<token>`
header), never the staff session, and have their own throttles. Sign-in answers are the same for every phone.
"""

from typing import Any, cast

from django.db import transaction
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema
from rest_framework import generics, serializers
from rest_framework.permissions import AllowAny
from rest_framework.request import Request
from rest_framework.response import Response

from accounts.serializers import ErrorSerializer
from config.errors import ApiError
from shop_accounts import services
from shop_accounts.auth import (
    IsShopCustomer,
    ShopAccountThrottle,
    ShopAuthThrottle,
    ShopCustomerAuthentication,
)
from shop_accounts.models import ShopAddress, ShopCustomer, ShopSession

ERROR = ErrorSerializer
MAX_ADDRESSES = 10
SIGN_IN_ERRORS = {400: ERROR, 429: ERROR, 503: ERROR}


class ShopCodeRequestSerializer(serializers.Serializer[object]):
    phone = serializers.CharField(max_length=30)
    name = serializers.CharField(max_length=120, required=False, allow_blank=True, default="")


class ShopCodeRequestedSerializer(serializers.Serializer[object]):
    status = serializers.CharField()
    message = serializers.CharField()


class ShopVerifySerializer(serializers.Serializer[object]):
    phone = serializers.CharField(max_length=30)
    code = serializers.RegexField(
        r"^\d{6}$", max_length=6, error_messages={"invalid": "Enter the 6 digit code."}
    )
    name = serializers.CharField(max_length=120, required=False, allow_blank=True, default="")
    guest_cart_token = serializers.CharField(max_length=64, required=False, allow_blank=True, default="")


class ShopCustomerSerializer(serializers.Serializer[Any]):
    reference = serializers.CharField()
    phone = serializers.CharField()
    name = serializers.CharField()
    email = serializers.CharField(allow_blank=True)
    phone_verified = serializers.SerializerMethodField()
    in_store_customer = serializers.SerializerMethodField()
    created_at = serializers.DateTimeField()

    def get_phone_verified(self, obj: ShopCustomer) -> bool:
        return obj.is_verified

    def get_in_store_customer(self, obj: ShopCustomer) -> str | None:
        return obj.pos_customer.reference if obj.pos_customer is not None else None


class ShopSignedInSerializer(serializers.Serializer[object]):
    token = serializers.CharField()
    expires_at = serializers.DateTimeField()
    customer = ShopCustomerSerializer()
    cart = serializers.JSONField(required=False)


class ShopProfileUpdateSerializer(serializers.Serializer[object]):
    name = serializers.CharField(max_length=120, required=False)
    email = serializers.EmailField(max_length=254, required=False, allow_blank=True)

    def validate_name(self, value: str) -> str:
        if not value.strip():
            raise serializers.ValidationError("Enter your name.")
        return value.strip()


class ShopAddressSerializer(serializers.ModelSerializer[ShopAddress]):
    class Meta:
        model = ShopAddress
        fields = [
            "id",
            "label",
            "recipient_name",
            "phone",
            "line1",
            "line2",
            "city",
            "region",
            "is_default",
        ]
        read_only_fields = ["id"]
        extra_kwargs = {
            "label": {"required": False},
            "phone": {"required": False},
            "line2": {"required": False},
            "region": {"required": False},
            "is_default": {"required": False},
        }

    def validate_phone(self, value: str) -> str:
        return services.clean_phone(value) if value.strip() else ""

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        for field in ("recipient_name", "line1", "city"):
            if field in attrs and not str(attrs[field]).strip():
                problem: dict[str, Any] = {field: "This field is required."}
                raise serializers.ValidationError(problem)
            if field in attrs:
                attrs[field] = str(attrs[field]).strip()
        return attrs


class ShopDeleteSerializer(serializers.Serializer[object]):
    confirm = serializers.CharField(max_length=10)

    def validate_confirm(self, value: str) -> str:
        if value != "DELETE":
            raise serializers.ValidationError("Type DELETE to confirm.")
        return value


class _Open(generics.GenericAPIView[Any]):
    """No login: the sign-in steps."""

    authentication_classes: list[Any] = []
    permission_classes = [AllowAny]
    throttle_classes = [ShopAuthThrottle]
    filter_backends = ()
    pagination_class = None


class _Signed(generics.GenericAPIView[Any]):
    """A signed-in customer only."""

    authentication_classes = [ShopCustomerAuthentication]
    permission_classes = [IsShopCustomer]
    throttle_classes = [ShopAccountThrottle]
    filter_backends = ()
    pagination_class = None

    def me(self, request: Request) -> ShopCustomer:
        return cast(ShopCustomer, request.user)


class RequestCodeView(_Open):
    serializer_class = ShopCodeRequestSerializer

    @extend_schema(
        operation_id="shopAuthRequestCode",
        tags=["shop"],
        auth=[],
        request=ShopCodeRequestSerializer,
        responses={202: ShopCodeRequestedSerializer, **SIGN_IN_ERRORS},
    )
    def post(self, request: Request) -> Response:
        data = ShopCodeRequestSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        services.request_code(request._request, data.validated_data["phone"], data.validated_data["name"])
        return Response(
            {"status": "code_sent", "message": "If that number can receive texts, a code is on its way."},
            status=202,
        )


class VerifyCodeView(_Open):
    serializer_class = ShopVerifySerializer

    @extend_schema(
        operation_id="shopAuthVerifyCode",
        tags=["shop"],
        auth=[],
        request=ShopVerifySerializer,
        responses={200: ShopSignedInSerializer, **SIGN_IN_ERRORS},
    )
    def post(self, request: Request) -> Response:
        data = ShopVerifySerializer(data=request.data)
        data.is_valid(raise_exception=True)
        v = data.validated_data
        signed = services.verify_code(request._request, v["phone"], v["code"], v["name"])
        body: dict[str, Any] = {
            "token": signed.token,
            "expires_at": signed.expires_at,
            "customer": ShopCustomerSerializer(signed.customer).data,
        }
        if v["guest_cart_token"]:
            from shop_accounts import cart as cart_service

            body["cart"] = cart_service.merge_guest_cart(signed.customer, v["guest_cart_token"])
        return Response(body, status=200)


class SignOutView(_Signed):
    @extend_schema(
        operation_id="shopAuthLogout",
        tags=["shop"],
        request=None,
        responses={204: None, 401: ERROR},
    )
    def post(self, request: Request) -> Response:
        services.sign_out(request._request, cast(ShopSession, request.auth))
        return Response(status=204)


class MeView(_Signed):
    serializer_class = ShopCustomerSerializer

    @extend_schema(
        operation_id="shopMeRetrieve",
        tags=["shop"],
        responses={200: ShopCustomerSerializer, 401: ERROR},
    )
    def get(self, request: Request) -> Response:
        return Response(ShopCustomerSerializer(self.me(request)).data)

    @extend_schema(
        operation_id="shopMeUpdate",
        tags=["shop"],
        request=ShopProfileUpdateSerializer,
        responses={200: ShopCustomerSerializer, 400: ERROR, 401: ERROR},
    )
    def patch(self, request: Request) -> Response:
        data = ShopProfileUpdateSerializer(data=request.data, partial=True)
        data.is_valid(raise_exception=True)
        me = self.me(request)
        changed = []
        for field, value in data.validated_data.items():
            if getattr(me, field) != value:
                setattr(me, field, value)
                changed.append(field)
        if changed:
            me.save(update_fields=changed)
            services.audit(request._request, me, "shop_profile_updated", {"fields": sorted(changed)})
        return Response(ShopCustomerSerializer(me).data)


class DeleteAccountView(_Signed):
    serializer_class = ShopDeleteSerializer

    @extend_schema(
        operation_id="shopMeDelete",
        tags=["shop"],
        request=ShopDeleteSerializer,
        responses={204: None, 400: ERROR, 401: ERROR},
    )
    def post(self, request: Request) -> Response:
        ShopDeleteSerializer(data=request.data).is_valid(raise_exception=True)
        services.delete_account(request._request, self.me(request))
        return Response(status=204)


class ExportView(_Signed):
    @extend_schema(
        operation_id="shopMeExport",
        tags=["shop"],
        responses={200: OpenApiTypes.OBJECT, 401: ERROR},
    )
    def get(self, request: Request) -> Response:
        return Response(services.export_account(request._request, self.me(request)))


class AddressListView(_Signed):
    serializer_class = ShopAddressSerializer

    @extend_schema(
        operation_id="shopAddressesList",
        tags=["shop"],
        responses={200: ShopAddressSerializer(many=True), 401: ERROR},
    )
    def get(self, request: Request) -> Response:
        return Response(ShopAddressSerializer(self.me(request).addresses.all(), many=True).data)

    @extend_schema(
        operation_id="shopAddressCreate",
        tags=["shop"],
        request=ShopAddressSerializer,
        responses={201: ShopAddressSerializer, 400: ERROR, 401: ERROR, 409: ERROR},
    )
    def post(self, request: Request) -> Response:
        me = self.me(request)
        data = ShopAddressSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        with transaction.atomic():
            ShopCustomer.objects.select_for_update().get(pk=me.pk)
            if me.addresses.count() >= MAX_ADDRESSES:
                raise ApiError(409, "address_limit", f"You can save up to {MAX_ADDRESSES} addresses.")
            first = not me.addresses.exists()
            make_default = bool(data.validated_data.get("is_default")) or first
            if make_default:
                me.addresses.filter(is_default=True).update(is_default=False)
            address = data.save(customer=me, is_default=make_default)
        return Response(ShopAddressSerializer(address).data, status=201)


class AddressDetailView(_Signed):
    serializer_class = ShopAddressSerializer

    def get_address(self, request: Request, id: int) -> ShopAddress:
        address = self.me(request).addresses.filter(pk=id).first()
        if address is None:
            raise ApiError(404, "not_found", "No such address.")
        return address

    @extend_schema(
        operation_id="shopAddressUpdate",
        tags=["shop"],
        request=ShopAddressSerializer,
        responses={200: ShopAddressSerializer, 400: ERROR, 401: ERROR, 404: ERROR},
    )
    def patch(self, request: Request, id: int) -> Response:
        me = self.me(request)
        with transaction.atomic():
            ShopCustomer.objects.select_for_update().get(pk=me.pk)
            address = self.get_address(request, id)
            data = ShopAddressSerializer(address, data=request.data, partial=True)
            data.is_valid(raise_exception=True)
            if data.validated_data.get("is_default"):
                me.addresses.exclude(pk=address.pk).filter(is_default=True).update(is_default=False)
            elif data.validated_data.get("is_default") is False and address.is_default:
                raise ApiError(
                    409, "default_address", "Make another address the default instead.", "is_default"
                )
            address = data.save()
        return Response(ShopAddressSerializer(address).data)

    @extend_schema(
        operation_id="shopAddressDelete",
        tags=["shop"],
        responses={204: None, 401: ERROR, 404: ERROR},
    )
    def delete(self, request: Request, id: int) -> Response:
        me = self.me(request)
        with transaction.atomic():
            ShopCustomer.objects.select_for_update().get(pk=me.pk)
            address = self.get_address(request, id)
            was_default = address.is_default
            address.delete()
            if was_default:
                nxt = me.addresses.order_by("id").first()
                if nxt is not None:
                    nxt.is_default = True
                    nxt.save(update_fields=["is_default"])
        return Response(status=204)

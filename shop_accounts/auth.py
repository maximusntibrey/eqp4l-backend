"""Customer authentication, kept apart from staff authentication (BST2.1).

A signed-in customer sends `Authorization: Customer <token>`. Views of the store opt in with
`authentication_classes = [ShopCustomerAuthentication]`; the staff views never list it, and these views never
list the staff session, so a customer token opens no staff endpoint and a staff session opens no customer one.
`request.user` is a `ShopCustomer`.
"""

import hashlib
from datetime import timedelta
from typing import Any

from django.utils import timezone
from rest_framework.authentication import BaseAuthentication
from rest_framework.exceptions import AuthenticationFailed
from rest_framework.permissions import BasePermission
from rest_framework.request import Request
from rest_framework.throttling import SimpleRateThrottle

from config.clientip import client_ip
from config.throttling import _Throttle
from shop_accounts.models import ShopCustomer, ShopSession

SCHEME = "Customer"
TOUCH_EVERY = timedelta(minutes=5)


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def bearer(request: Request) -> str | None:
    header = request.headers.get("Authorization", "")
    scheme, _, token = header.partition(" ")
    return token.strip() if scheme == SCHEME and token.strip() else None


class ShopCustomerAuthentication(BaseAuthentication):
    def authenticate(self, request: Request) -> tuple[ShopCustomer, ShopSession] | None:
        token = bearer(request)
        if token is None:
            return None
        now = timezone.now()
        session = (
            ShopSession.objects.select_related("customer")
            .filter(token_hash=hash_token(token), revoked_at__isnull=True, expires_at__gt=now)
            .first()
        )
        if session is None or session.customer.deleted_at is not None:
            raise AuthenticationFailed("Sign in again.")
        if now - session.last_seen_at > TOUCH_EVERY:
            ShopSession.objects.filter(pk=session.pk).update(last_seen_at=now)
        return session.customer, session

    def authenticate_header(self, request: Request) -> str:
        return SCHEME


class IsShopCustomer(BasePermission):
    """A signed-in store customer (a verified phone: a session exists only after verification)."""

    def has_permission(self, request: Request, view: Any) -> bool:
        return isinstance(request.user, ShopCustomer)


class ShopAuthThrottle(_Throttle):
    """Sign-in requests (ask for a code, verify it), per client address."""

    scope = "shop_auth"

    def get_cache_key(self, request: Request, view: Any) -> str:
        return self.cache_format % {"scope": self.scope, "ident": self.get_ident(request)}


class ShopGuestCartThrottle(_Throttle):
    scope = "shop_guest_cart"

    def get_cache_key(self, request: Request, view: Any) -> str:
        return self.cache_format % {"scope": self.scope, "ident": self.get_ident(request)}


class ShopAccountThrottle(SimpleRateThrottle):
    """A signed-in customer's own requests, per customer (never mixed with staff counters); an anonymous
    caller
    (a guest cart) is counted per address."""

    scope = "shop_account"

    def get_rate(self) -> str | None:
        from django.conf import settings

        rate: str | None = settings.THROTTLE_RATES.get(self.scope)
        return rate

    def get_cache_key(self, request: Request, view: Any) -> str:
        user = request.user
        ident = f"shop-{user.pk}" if isinstance(user, ShopCustomer) else (client_ip(request) or "unknown")
        return self.cache_format % {"scope": self.scope, "ident": ident}

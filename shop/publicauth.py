"""Authentication and throttling for the public API (BST1.2).

A request may carry `X-Api-Key`. No key is allowed (the public catalogue stays open) and gets the per-address
limit; a valid key gets its own, higher limit counted per key; a key that is wrong or revoked is counted per
address like an anonymous call, then answered 401 (429 once the address limit is spent).
"""

from typing import Any

from django.conf import settings
from rest_framework.authentication import BaseAuthentication
from rest_framework.request import Request

from config.throttling import PublicRateThrottle
from shop import apikeys
from shop.models import ApiKey

HEADER = "X-Api-Key"


class ApiKeyAuthentication(BaseAuthentication):
    """Never signs anyone in: it only validates the key and remembers it on the request."""

    def authenticate(self, request: Request) -> None:
        key, invalid = apikeys.resolve(request.headers.get(HEADER))
        request._request.api_key = key  # type: ignore[attr-defined]
        request._request.api_key_invalid = invalid  # type: ignore[attr-defined]
        return None


def request_key(request: Request) -> ApiKey | None:
    key: ApiKey | None = getattr(request._request, "api_key", None)
    return key


class PublicKeyRateThrottle(PublicRateThrottle):
    """Per address without a key; per key, at the key's own rate, with one."""

    def get_rate(self) -> str | None:
        key = getattr(self, "_key", None)
        if key is not None:
            return key.rate_limit or str(settings.THROTTLE_RATES.get("public_key", "600/min"))
        return super().get_rate()

    def allow_request(self, request: Request, view: Any) -> bool:
        self._key = request_key(request)
        # SimpleRateThrottle reads the rate once in __init__; read it again for this request
        self.rate = self.get_rate()
        self.num_requests, self.duration = self.parse_rate(self.rate)
        allowed = super().allow_request(request, view)
        if allowed and getattr(request._request, "api_key_invalid", False):
            # a wrong or revoked key counts against the address limit first (429 once spent), then 401
            raise apikeys.invalid_key_error()
        return allowed

    def get_cache_key(self, request: Request, view: Any) -> str:
        key = request_key(request)
        ident = f"key-{key.pk}" if key is not None else self.get_ident(request)
        return self.cache_format % {"scope": "public_key" if key is not None else self.scope, "ident": ident}

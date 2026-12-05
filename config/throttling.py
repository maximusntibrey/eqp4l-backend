"""Rate limits (B13.3): 429 with `Retry-After`, counted per client address or per signed-in user.

- `AuthRateThrottle` (scope `auth`): login and password change, per client address.
- `WriteRateThrottle` (scope `writes`, the default for every view): state-changing requests, per signed-in
user.
- `PublicRateThrottle` (scope `public`): for routes with no login (share links and the public API, B14.x and
  B15.x), per client address. Nothing public exists yet; the class is ready and tested.

Rates come from `settings.THROTTLE_RATES` ("30/min"), read at request time so tests can change them. Counters
live in Django's cache; the default per-process cache counts per worker, which is the safe direction (a worker
may allow a little more, never less than its own limit). A shared cache is a deployment choice.
"""

from typing import Any

from django.conf import settings
from rest_framework.request import Request
from rest_framework.throttling import SimpleRateThrottle

from config.clientip import client_ip


class _Throttle(SimpleRateThrottle):
    def get_rate(self) -> str | None:
        rate: str | None = settings.THROTTLE_RATES.get(self.scope or "")
        return rate

    def get_ident(self, request: Request) -> str:
        return client_ip(request) or "unknown"


class AuthRateThrottle(_Throttle):
    scope = "auth"

    def get_cache_key(self, request: Request, view: Any) -> str:
        return self.cache_format % {"scope": self.scope, "ident": self.get_ident(request)}


class PublicRateThrottle(_Throttle):
    scope = "public"

    def get_cache_key(self, request: Request, view: Any) -> str:
        return self.cache_format % {"scope": self.scope, "ident": self.get_ident(request)}


class ReadRateThrottle(_Throttle):
    """Scope `reads` (B14.15/B14.16 follow-up): heavy read endpoints such as reports, per signed-in user."""

    scope = "reads"

    def get_cache_key(self, request: Request, view: Any) -> str:
        user = request.user
        ident = f"user-{user.pk}" if user is not None and user.is_authenticated else self.get_ident(request)
        return self.cache_format % {"scope": self.scope, "ident": ident}


class WriteRateThrottle(_Throttle):
    scope = "writes"

    def allow_request(self, request: Request, view: Any) -> bool:
        if request.method in ("GET", "HEAD", "OPTIONS"):
            return True
        return super().allow_request(request, view)

    def get_cache_key(self, request: Request, view: Any) -> str:
        user = request.user
        ident = f"user-{user.pk}" if user is not None and user.is_authenticated else self.get_ident(request)
        return self.cache_format % {"scope": self.scope, "ident": ident}

"""The client's IP address, correct behind the host's proxy (B13.3).

Behind a proxy `REMOTE_ADDR` is the proxy, so every user would share one address for the login lockout, the
throttles and the audit trail. `NUM_PROXIES` says how many proxies sit in front of the app (Railway: 1).
With 0 the
header is ignored (a client can write anything in `X-Forwarded-For`); with N the address is the entry N
places from
the RIGHT, the one the outermost trusted proxy appended, so a client cannot choose it by sending extra
entries.
"""

from django.conf import settings
from django.http import HttpRequest
from rest_framework.request import Request


def client_ip(request: HttpRequest | Request | None) -> str | None:
    if request is None:
        return None
    meta = request.META
    proxies = int(getattr(settings, "NUM_PROXIES", 0))
    forwarded = [part.strip() for part in meta.get("HTTP_X_FORWARDED_FOR", "").split(",") if part.strip()]
    if proxies > 0 and forwarded:
        return forwarded[-min(proxies, len(forwarded))]
    return meta.get("REMOTE_ADDR") or None

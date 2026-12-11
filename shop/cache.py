"""HTTP caching for the public catalogue (BST1.2): a short shared-cache lifetime and revalidation by ETag.

The catalogue changes (stock, price, publish state), so responses live 30 seconds and may be served stale for
60 more while the cache revalidates: an item that is unpublished stops being served within that window, never
later. A cache or the storefront sends `If-None-Match` and gets 304 with no body while nothing changed.
Errors are never cached.
"""

import hashlib
import json
from typing import Any

from rest_framework.request import Request
from rest_framework.response import Response

CACHE_CONTROL = "public, max-age=30, stale-while-revalidate=60"


def etag_of(data: Any) -> str:
    body = json.dumps(data, sort_keys=True, default=str, separators=(",", ":"))
    return '"' + hashlib.sha256(body.encode()).hexdigest()[:32] + '"'


def _matches(header: str, etag: str) -> bool:
    return any(part.strip().removeprefix("W/") == etag for part in header.split(","))


def cached(request: Request, data: Any) -> Response:
    """The data as a cacheable 200, or a 304 when the caller already holds this exact version."""
    etag = etag_of(data)
    if _matches(request.headers.get("If-None-Match", ""), etag):
        response = Response(status=304)
    else:
        response = Response(data)
    response["ETag"] = etag
    response["Cache-Control"] = CACHE_CONTROL
    return response


def no_store(response: Response) -> Response:
    response["Cache-Control"] = "no-store"
    return response

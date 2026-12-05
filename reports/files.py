"""Helpers shared by the views that return a file (receipt PDF, report exports)."""

import hashlib
from collections.abc import Iterable
from typing import Any

from django.http import HttpResponse
from rest_framework.negotiation import DefaultContentNegotiation
from rest_framework.renderers import BaseRenderer
from rest_framework.request import Request

from reports.render import CONTENT_TYPES


class IgnoreAcceptNegotiation(DefaultContentNegotiation):
    """These endpoints answer in the format asked for by the URL or the query, so an `Accept: application/pdf`
    header must not turn into a 406 from the JSON-only renderer list."""

    def select_renderer(
        self, request: Request, renderers: Iterable[BaseRenderer], format_suffix: str | None = None
    ) -> tuple[BaseRenderer, str]:
        first = next(iter(renderers))
        return first, first.media_type


def file_response(content: bytes, kind: str, filename: str) -> HttpResponse:
    """A download. `no-store`: the file can carry a customer's name and phone number."""
    response = HttpResponse(content, content_type=CONTENT_TYPES[kind])
    response["Content-Disposition"] = f'attachment; filename="{filename}"'
    response["Cache-Control"] = "no-store"
    response["X-Content-Type-Options"] = "nosniff"
    return response


def sha256(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def audit_params(params: dict[str, Any]) -> dict[str, Any]:
    """The filters of a report as JSON-safe values for the audit row (dates as text)."""
    return {k: (v.isoformat() if hasattr(v, "isoformat") else v) for k, v in params.items() if k != "export"}

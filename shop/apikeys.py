"""Hashed API keys for the storefront (BST1.2): `p4l_` plus 128 secret bits; only the hash is kept."""

import hashlib
from datetime import timedelta

from django.utils import timezone

from config.errors import ApiError
from shop.models import ApiKey

KEY_PREFIX = "p4l_"
SHOWN_PREFIX = 10  # characters of the key kept in clear (KEY_PREFIX plus six secret characters)
TOUCH_EVERY = timedelta(minutes=1)  # `last_used_at` is written at most once a minute per key


def hash_key(raw: str) -> str:
    return hashlib.sha256(raw.encode()).hexdigest()


def make_key_from_token(token: str) -> str:
    return f"{KEY_PREFIX}{token}"


def find_key(raw: str) -> ApiKey | None:
    """The live key for this raw value, or None. A revoked key is never returned."""
    if not raw.startswith(KEY_PREFIX) or len(raw) > 100:
        return None
    return ApiKey.objects.filter(key_hash=hash_key(raw), revoked_at__isnull=True).first()


def invalid_key_error() -> ApiError:
    return ApiError(401, "invalid_api_key", "The API key is not valid.")


def resolve(raw: str | None) -> tuple[ApiKey | None, bool]:
    """(key, invalid). No header: (None, False). A header matching no live key: (None, True), so the caller
    can count the attempt against the address limit before answering 401. Wrong-format values cost no
    query."""
    if raw is None or raw == "":
        return None, False
    key = find_key(raw.strip())
    if key is None:
        return None, True
    now = timezone.now()
    if key.last_used_at is None or now - key.last_used_at > TOUCH_EVERY:
        ApiKey.objects.filter(pk=key.pk).update(last_used_at=now)
    return key, False

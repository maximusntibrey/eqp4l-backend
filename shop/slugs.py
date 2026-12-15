"""Readable item URL names (BST6.1): made from the display name (brand and name), unique, kept once made.

A slug is lower-case ASCII letters, digits and single dashes, at most 80 characters, and always holds a
letter, so it can never be mistaken for a numeric id. Pure functions here; the writes are in `shop.services`.
"""

import re

from django.utils.text import slugify

MAX_SLUG = 80
SLUG_RE = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")


def valid_slug(value: str) -> bool:
    return len(value) <= MAX_SLUG and bool(SLUG_RE.match(value)) and any(c.isalpha() for c in value)


def display_name(name: str, brand: str | None) -> str:
    """The staff app's display name rule: the brand is not repeated when the name starts with it."""
    brand = (brand or "").strip()
    if not brand or name.casefold().startswith(brand.casefold()):
        return name
    return f"{brand} {name}"


def slug_base(name: str, brand: str | None) -> str:
    base = slugify(display_name(name, brand), allow_unicode=False)[:MAX_SLUG].strip("-")
    if not any(c.isalpha() for c in base):
        base = f"item-{base}".strip("-")[:MAX_SLUG].strip("-")
    return base


def candidate(base: str, n: int) -> str:
    """`base` for n == 1, else `base-n`, cut so the whole stays within the limit."""
    if n <= 1:
        return base
    tail = f"-{n}"
    return base[: MAX_SLUG - len(tail)].strip("-") + tail

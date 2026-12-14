"""What the public may see (BST1.2): THE publish rule, in one place.

An item is public only when ALL hold: it is Active, it has a price, and it is switched on for the website
(`Item.show_on_website`, set only through `PATCH /online-items/{id}/` by Super Admin or Website Admin). Every
public endpoint starts from `published_items()`; there is no other way in, so nothing unpublished can leak
through search, filters, categories, detail or a cache.
"""

from typing import Any

from django.db.models import Count, Q

from branches.models import Location, LocationKind
from inventory.models import Category, Item, ItemStatus


def published_items() -> Any:
    return Item.objects.filter(status=ItemStatus.ACTIVE, price__isnull=False, show_on_website=True)


def is_publishable(item: Item) -> str | None:
    """None when the item may be published, else the plain reason it may not."""
    if item.status != ItemStatus.ACTIVE:
        return "Only an Active item can be published online."
    if not hasattr(item, "price"):
        return "Set a price before publishing the item online."
    return None


def public_branches() -> Any:
    return Location.objects.filter(kind=LocationKind.BRANCH, is_active=True).order_by("name", "id")


def public_categories() -> Any:
    live = Q(items__status=ItemStatus.ACTIVE, items__price__isnull=False, items__show_on_website=True)
    return (
        Category.objects.annotate(item_count=Count("items", filter=live, distinct=True))
        .filter(item_count__gt=0)
        .order_by("display_order", "name")
    )

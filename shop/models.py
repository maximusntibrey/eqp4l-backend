"""Online store backend models (BST1.2, CR17). New tables only: the publish flag stays `Item.show_on_website`.

`ItemOnline` holds the online-only fields of an item (SEO text, featured flag, who published and when).
`ApiKey` is a key for the storefront's server: only its SHA-256 hash is stored, so a database copy can never
reveal a working key. The key itself is shown once, at creation.
"""

from datetime import datetime

from django.conf import settings
from django.db import models
from django.utils import timezone

from config.append_only import AppendOnlyModel
from config.dbutils import choice_check

USER = settings.AUTH_USER_MODEL


class ItemOnline(models.Model):
    item = models.OneToOneField("inventory.Item", on_delete=models.CASCADE, related_name="online")
    seo_title = models.CharField(max_length=70, blank=True, default="")
    seo_description = models.CharField(max_length=160, blank=True, default="")
    featured = models.BooleanField(default=False)
    best_seller = models.BooleanField(default=False)  # BST6.1
    new_arrival = models.BooleanField(default=False)
    # Order inside each shelf, lowest first (ties by name): one number per shelf, so an item may sit first
    # among the best sellers and last among the featured.
    featured_order = models.PositiveIntegerField(default=0)
    best_seller_order = models.PositiveIntegerField(default=0)
    new_arrival_order = models.PositiveIntegerField(default=0)
    # The readable URL name (BST6.1): made once from the display name when the item is first published and
    # then kept; an admin may change it, and the old ones keep redirecting (`old_slugs`).
    slug = models.CharField(max_length=80, blank=True, default="")
    old_slugs = models.JSONField(default=list, blank=True)
    published_at = models.DateTimeField(null=True, blank=True)
    published_by = models.ForeignKey(USER, null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["slug"], condition=~models.Q(slug=""), name="item_online_unique_slug"
            )
        ]


class ApiKey(models.Model):
    name = models.CharField(max_length=80)
    prefix = models.CharField(
        max_length=16
    )  # the first characters, shown in lists so a key can be recognised
    key_hash = models.CharField(max_length=64, unique=True)  # SHA-256 hex of the whole key
    rate_limit = models.CharField(max_length=20, blank=True, default="")  # "600/min"; empty = the default
    created_by = models.ForeignKey(USER, on_delete=models.PROTECT, related_name="+")
    created_at = models.DateTimeField(default=timezone.now)
    last_used_at = models.DateTimeField(null=True, blank=True)
    revoked_at = models.DateTimeField(null=True, blank=True)
    revoked_by = models.ForeignKey(USER, null=True, blank=True, on_delete=models.PROTECT, related_name="+")


# ---- store CMS (BST5.1) ----


class CmsKind(models.TextChoices):
    BANNER = "banner"
    SLIDE = "slide"
    PROMO = "promo"
    ANNOUNCEMENT = "announcement"
    COLLECTION = "collection"
    PAGE = "page"
    CATEGORY_TILE = "category_tile"  # BST6.1: the picture and words of a category on the home page
    MENU = "menu"  # one link of the header menu or a footer column (`group` says which)
    FOOTER = "footer"  # one footer text (slug: about, copyright, ...)
    SOCIAL = "social"  # one social link (slug: the network)
    TRUST = "trust"  # one item of the trust strip (icon, title, subtitle)


class CmsStatus(models.TextChoices):
    DRAFT = "draft"
    PUBLISHED = "published"


class CmsBlock(models.Model):
    kind = models.CharField(max_length=14, choices=CmsKind.choices)
    slug = models.CharField(max_length=60, blank=True, default="")  # pages and collections
    title = models.CharField(max_length=200, blank=True, default="")
    subtitle = models.CharField(max_length=300, blank=True, default="")
    body = models.TextField(blank=True, default="")  # plain text: the storefront escapes it
    link_url = models.CharField(max_length=300, blank=True, default="")
    button_label = models.CharField(max_length=60, blank=True, default="")
    badge = models.CharField(max_length=60, blank=True, default="")  # BST6.1: small label on a slide or promo
    title_accent = models.CharField(
        max_length=80, blank=True, default=""
    )  # the highlighted part of a headline
    title_end = models.CharField(max_length=200, blank=True, default="")  # the headline after the accent
    accent_text = models.CharField(max_length=80, blank=True, default="")  # the handwritten line
    icon = models.CharField(max_length=40, blank=True, default="")  # icon name from the storefront's set
    group = models.CharField(max_length=40, blank=True, default="")  # menu: "header" or a footer column
    category = models.ForeignKey(
        "inventory.Category", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    image = models.CharField(max_length=255, blank=True, default="")
    alt_text = models.CharField(max_length=200, blank=True, default="")
    seo_title = models.CharField(max_length=70, blank=True, default="")
    seo_description = models.CharField(max_length=160, blank=True, default="")
    position = models.IntegerField(default=0)
    status = models.CharField(max_length=10, choices=CmsStatus.choices, default=CmsStatus.DRAFT)
    starts_at = models.DateTimeField(null=True, blank=True)
    ends_at = models.DateTimeField(null=True, blank=True)
    version = models.PositiveIntegerField(default=1)  # the content revision; also the optimistic check
    preview_hash = models.CharField(max_length=64, blank=True, default="")
    preview_expires_at = models.DateTimeField(null=True, blank=True)
    created_by = models.ForeignKey(USER, on_delete=models.PROTECT, related_name="+")
    created_at = models.DateTimeField(default=timezone.now)
    updated_by = models.ForeignKey(USER, null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["kind", "position", "id"]
        constraints = [
            choice_check("kind", CmsKind, "cms_blocks_kind_valid"),
            choice_check("status", CmsStatus, "cms_blocks_status_valid"),
            models.UniqueConstraint(
                fields=["kind", "slug"], condition=~models.Q(slug=""), name="cms_blocks_unique_slug_per_kind"
            ),
            models.CheckConstraint(
                condition=models.Q(image="") | models.Q(alt_text__gt=""), name="cms_blocks_image_needs_alt"
            ),
            models.CheckConstraint(
                condition=models.Q(starts_at__isnull=True)
                | models.Q(ends_at__isnull=True)
                | models.Q(ends_at__gt=models.F("starts_at")),
                name="cms_blocks_window_order",
            ),
            models.CheckConstraint(
                condition=~models.Q(kind__in=["page", "collection", "footer", "social"])
                | models.Q(slug__gt=""),
                name="cms_blocks_slug_for_pages",
            ),
            models.UniqueConstraint(
                fields=["category"],
                condition=models.Q(kind="category_tile"),
                name="cms_blocks_one_tile_per_category",
            ),
            models.CheckConstraint(
                condition=models.Q(kind="category_tile", category__isnull=False)
                | (~models.Q(kind="category_tile") & models.Q(category__isnull=True)),
                name="cms_blocks_category_only_for_tiles",
            ),
            models.CheckConstraint(condition=models.Q(version__gte=1), name="cms_blocks_version_positive"),
        ]
        indexes = [models.Index(fields=["kind", "status"], name="cms_blocks_kind_status")]

    def __str__(self) -> str:
        return f"{self.kind}:{self.slug or self.pk}"

    def live_state(self, now: datetime | None = None) -> str:
        """draft, scheduled (published, not started), live, or expired (published, window over)."""
        now = now or timezone.now()
        if self.status != CmsStatus.PUBLISHED:
            return "draft"
        if self.starts_at is not None and self.starts_at > now:
            return "scheduled"
        if self.ends_at is not None and self.ends_at <= now:
            return "expired"
        return "live"


class CmsBlockItem(models.Model):
    """An item shown in a collection, in order."""

    block = models.ForeignKey(CmsBlock, on_delete=models.CASCADE, related_name="items")
    item = models.ForeignKey("inventory.Item", on_delete=models.PROTECT, related_name="+")
    position = models.IntegerField(default=0)

    class Meta:
        ordering = ["position", "id"]
        constraints = [models.UniqueConstraint(fields=["block", "item"], name="cms_block_items_unique")]


class CmsRevision(AppendOnlyModel):
    """One saved version of a block's content: what rollback restores. Never edited or deleted."""

    block = models.ForeignKey(CmsBlock, on_delete=models.PROTECT, related_name="revisions")
    version = models.PositiveIntegerField()
    snapshot = models.JSONField()
    reason = models.CharField(max_length=200, blank=True, default="")
    actor = models.ForeignKey(USER, on_delete=models.PROTECT, related_name="+")
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["version"]
        constraints = [models.UniqueConstraint(fields=["block", "version"], name="cms_revisions_unique")]

    def __str__(self) -> str:
        return f"{self.block_id} v{self.version}"


# ---- store settings (BST1.3) ----


class StoreSettings(models.Model):
    """The one global settings row (pk 1), made by the first change; a read never writes.

    Defaults come from docs/STOREFRONT_PLAN.md section 2: unpaid online-payment orders hold stock for two
    hours (decision 6); cash on pickup needs a verified account, allows two open orders and drops the option
    after repeated no-shows (decision 10, the strike count is an open question, OQ-BST1-3)."""

    unpaid_hold_minutes = models.PositiveIntegerField(default=120)
    cash_requires_verified_account = models.BooleanField(default=True)
    cash_max_open_orders = models.PositiveSmallIntegerField(default=2)
    cash_no_show_strike_limit = models.PositiveSmallIntegerField(default=3)
    contact_phone = models.CharField(max_length=30, blank=True, default="")
    contact_email = models.EmailField(blank=True, default="")
    contact_address = models.CharField(max_length=300, blank=True, default="")
    updated_at = models.DateTimeField(auto_now=True)
    updated_by = models.ForeignKey(USER, null=True, blank=True, on_delete=models.PROTECT, related_name="+")

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(unpaid_hold_minutes__gte=5, unpaid_hold_minutes__lte=1440),
                name="store_settings_hold_range",
            ),
            models.CheckConstraint(
                condition=models.Q(cash_max_open_orders__gte=1, cash_max_open_orders__lte=10),
                name="store_settings_cash_open_range",
            ),
            models.CheckConstraint(
                condition=models.Q(cash_no_show_strike_limit__gte=1, cash_no_show_strike_limit__lte=20),
                name="store_settings_strike_range",
            ),
        ]


class BranchStoreSettings(models.Model):
    """Per branch: is pickup offered, and the opening hours that define the "next business day".

    `opening_hours` is a list of {day (0 Monday to 6 Sunday), opens "HH:MM", closes "HH:MM"}, one entry per
    open day, kept in day order. A branch with no row has pickup off and no hours."""

    location = models.OneToOneField(
        "branches.Location", on_delete=models.PROTECT, related_name="store_settings"
    )
    pickup_enabled = models.BooleanField(default=False)
    opening_hours = models.JSONField(default=list, blank=True)
    # BST6.1: what the public branch list shows besides the hours
    address = models.CharField(max_length=300, blank=True, default="")
    phone = models.CharField(max_length=30, blank=True, default="")
    map_url = models.CharField(max_length=300, blank=True, default="")
    updated_at = models.DateTimeField(auto_now=True)
    updated_by = models.ForeignKey(USER, null=True, blank=True, on_delete=models.PROTECT, related_name="+")

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(pickup_enabled=False) | ~models.Q(opening_hours=[]),
                name="branch_store_pickup_needs_hours",
            ),
        ]

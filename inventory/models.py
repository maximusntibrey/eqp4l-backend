import uuid
from decimal import Decimal

from django.conf import settings
from django.contrib.postgres.indexes import GinIndex
from django.db import models
from django.db.models.functions import Lower

from config.dbutils import choice_check


class AttributeDataType(models.TextChoices):
    TEXT = "text"
    NUMBER = "number"
    DECIMAL = "decimal"
    BOOLEAN = "boolean"
    SELECT = "select"
    MULTISELECT = "multiselect"
    DATE = "date"  # ISO 8601 calendar date, YYYY-MM-DD, stored as text


class Category(models.Model):
    """Generic category with dynamic attributes. Internal key is slug-like for API use."""

    internal_key = models.CharField(max_length=50, unique=True)  # slug-like, fixed once created
    name = models.CharField(max_length=50)  # display name, unique in any letter case
    is_active = models.BooleanField(default=True)  # false = cannot be chosen for new items
    display_order = models.IntegerField(default=0)

    class Meta:
        verbose_name_plural = "categories"
        ordering = ["display_order", "name"]
        constraints = [
            # the API refuses a clash in any letter case; the database has the last word (B12.2)
            models.UniqueConstraint(Lower("name"), name="categories_unique_name_ci"),
        ]

    def __str__(self) -> str:
        return self.name


class Attribute(models.Model):
    """Dynamic attribute definition per category."""

    category = models.ForeignKey(Category, on_delete=models.CASCADE, related_name="attributes")
    internal_key = models.CharField(max_length=50)  # fixed once created; unique within the category
    name = models.CharField(max_length=100)  # display name
    data_type = models.CharField(max_length=20, choices=AttributeDataType.choices)
    options = models.JSONField(default=list, blank=True)  # List of options for select/multiselect
    required = models.BooleanField(default=False)  # required to activate an item (same rule as key specs)
    is_active = models.BooleanField(default=True)  # false = cannot be set on items; stored values are kept
    display_order = models.IntegerField(default=0)
    unit = models.CharField(max_length=20, blank=True, default="")  # shown next to the value, e.g. kg
    help_text = models.CharField(max_length=200, blank=True, default="")  # hint under the input
    is_searchable = models.BooleanField(default=False)  # offered as a filter in item search (B13.13)
    show_in_list = models.BooleanField(default=False)  # shown as a column in item lists (B13.13)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["category", "internal_key"], name="attributes_unique_key_per_category"
            )
        ]
        ordering = ["display_order", "name"]

    def __str__(self) -> str:
        return f"{self.category.name}: {self.name}"


class Brand(models.Model):
    name = models.CharField(max_length=80, unique=True)
    is_active = models.BooleanField(default=True)  # false = cannot be chosen for new items (OQ-20)

    def __str__(self) -> str:
        return self.name


class ItemStatus(models.TextChoices):
    DRAFT = "draft"
    ACTIVE = "active"
    DISCONTINUED = "discontinued"


class Item(models.Model):
    """One row per SKU (MVP). Cost is NOT here: it lives in ItemCost so BA/FS serializers cannot reach it."""

    sku = models.CharField(max_length=40, unique=True)
    name = models.CharField(max_length=200)
    category = models.ForeignKey(Category, on_delete=models.PROTECT, related_name="items")
    brand = models.ForeignKey(Brand, on_delete=models.PROTECT, related_name="items")
    description = models.TextField(blank=True)
    unit_of_measure = models.CharField(max_length=20, default="piece")
    status = models.CharField(max_length=20, choices=ItemStatus.choices, default=ItemStatus.DRAFT)
    dynamic_attributes = models.JSONField(default=dict, blank=True)  # CR1: dynamic attribute values
    image = models.CharField(max_length=255, blank=True)
    show_on_website = models.BooleanField(default=False)
    search_keywords = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    updated_at = models.DateTimeField(auto_now=True)
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )

    class Meta:
        constraints = [
            choice_check("status", ItemStatus, "items_status_valid"),
        ]
        indexes = [
            # D1 (B12.4): values are JSONB; containment (@>) serves equals and multi-select filters
            GinIndex(
                fields=["dynamic_attributes"], name="items_dynamic_attrs_gin", opclasses=["jsonb_path_ops"]
            ),
        ]

    def __str__(self) -> str:
        return self.sku


class ItemPrice(models.Model):
    """The base price range of one SKU, GHS 2 dp (CR6, CR8; B12.8). The maximum is the list price.

    `selling_price` is only a read-only alias of the maximum, kept for the transition (see the contract).
    Table name kept from the single-price era; the planned model calls it `price_ranges` (ERD s2a).
    """

    item = models.OneToOneField(Item, on_delete=models.PROTECT, related_name="price")
    # lowest a seller may charge; empty until SA or WA enter it (B13.17, owner OQ-54): no sale without it
    min_price = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    max_price = models.DecimalField(max_digits=12, decimal_places=2)  # the list price
    updated_at = models.DateTimeField(auto_now=True)
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )

    class Meta:
        constraints = [
            models.CheckConstraint(condition=models.Q(min_price__gt=0), name="item_prices_min_positive"),
            models.CheckConstraint(
                condition=models.Q(max_price__gte=models.F("min_price")), name="item_prices_min_le_max"
            ),
        ]

    @property
    def selling_price(self) -> Decimal:
        """Read-only alias of `max_price` (the list price)."""
        return self.max_price


class BranchPrice(models.Model):
    """A branch override of the base range (CR6; B12.9): one per item per branch, reason required."""

    item = models.ForeignKey(Item, on_delete=models.PROTECT, related_name="branch_prices")
    location = models.ForeignKey("branches.Location", on_delete=models.PROTECT, related_name="+")  # a branch
    min_price = models.DecimalField(max_digits=12, decimal_places=2)
    max_price = models.DecimalField(max_digits=12, decimal_places=2)  # the list price at this branch
    reason = models.CharField(max_length=200)
    created_at = models.DateTimeField(auto_now_add=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    updated_at = models.DateTimeField(auto_now=True)
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["item", "location"], name="branch_prices_one_per_item_branch"),
            models.CheckConstraint(condition=models.Q(min_price__gt=0), name="branch_prices_min_positive"),
            models.CheckConstraint(
                condition=models.Q(max_price__gte=models.F("min_price")), name="branch_prices_min_le_max"
            ),
        ]


class ItemCost(models.Model):
    """Average cost per SKU across all locations, numeric(14,4) (OQ-16). Never serialised for BA or FS."""

    item = models.OneToOneField(Item, primary_key=True, on_delete=models.PROTECT, related_name="cost")
    average_cost = models.DecimalField(max_digits=14, decimal_places=4)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=models.Q(average_cost__gte=0), name="item_costs_non_negative")
        ]


class StockBalance(models.Model):
    """Buckets per SKU per location. Written only by the stock service (stock_ledger.services)."""

    location = models.ForeignKey("branches.Location", on_delete=models.PROTECT, related_name="balances")
    item = models.ForeignKey(Item, on_delete=models.PROTECT, related_name="balances")
    on_hand = models.IntegerField(default=0)
    reserved = models.IntegerField(default=0)
    quarantined = models.IntegerField(default=0)
    bin_label = models.CharField(max_length=40, blank=True)
    reorder_level = models.IntegerField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["location", "item"], name="stock_balances_location_item"),
            models.CheckConstraint(condition=models.Q(on_hand__gte=0), name="stock_on_hand_non_negative"),
            models.CheckConstraint(condition=models.Q(reserved__gte=0), name="stock_reserved_non_negative"),
            models.CheckConstraint(
                condition=models.Q(reserved__lte=models.F("on_hand")), name="stock_reserved_within_on_hand"
            ),
            models.CheckConstraint(
                condition=models.Q(quarantined__gte=0), name="stock_quarantined_non_negative"
            ),
            models.CheckConstraint(
                condition=models.Q(reorder_level__isnull=True) | models.Q(reorder_level__gte=0),
                name="stock_reorder_level_non_negative",
            ),
        ]


class ImportBatch(models.Model):
    """One committed CSV import (FIX-9). Its id is the source_id of the csv_import ledger rows. Immutable."""

    reference = models.CharField(max_length=20, unique=True)  # IMP-000001
    kind = models.CharField(max_length=40, default="items_and_opening_stock")
    location = models.ForeignKey("branches.Location", on_delete=models.PROTECT, related_name="+")
    file_name = models.CharField(max_length=255, blank=True)
    row_count = models.IntegerField(default=0)
    imported_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, on_delete=models.PROTECT, related_name="+"
    )
    imported_at = models.DateTimeField(auto_now_add=True)
    operation_id = models.UUIDField(unique=True, default=uuid.uuid4)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=models.Q(row_count__gte=0), name="import_rows_non_negative")
        ]

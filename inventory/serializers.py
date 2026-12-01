"""Item, brand and stock shapes (contract schemas Item, ItemWithCost, ItemWrite, Brand, StockBalance).

Cost lives only in the `*WithCost` classes, which only the SA/WA-only endpoints use.
"""

from typing import Any

from django.core.exceptions import ObjectDoesNotExist
from django.core.files.storage import default_storage
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers

from inventory.models import Attribute, AttributeDataType, Brand, Category, Item, ItemStatus, StockBalance
from inventory.services import money
from stock_ledger.models import StockMovement


class AttributeSerializer(serializers.ModelSerializer[Attribute]):
    class Meta:
        model = Attribute
        fields = [
            "id",
            "internal_key",
            "name",
            "data_type",
            "options",
            "required",
            "is_active",
            "display_order",
            "unit",
            "help_text",
            "is_searchable",
            "show_in_list",
        ]


class CategorySerializer(serializers.ModelSerializer[Category]):
    attributes = AttributeSerializer(many=True, read_only=True)

    class Meta:
        model = Category
        fields = [
            "id",
            "internal_key",
            "name",
            "is_active",
            "display_order",
            "attributes",
        ]


class CategoryWriteSerializer(serializers.Serializer[object]):
    """Create needs internal_key and name; PATCH sends name and/or is_active (the key is fixed)."""

    internal_key = serializers.CharField(max_length=50, required=False)
    name = serializers.CharField(max_length=50, required=False)
    is_active = serializers.BooleanField(required=False)


class AttributeWriteSerializer(serializers.Serializer[object]):
    """Create needs name and data_type (the key is generated from the name when omitted); PATCH sends name,
    options, required, is_active, unit, help_text, is_searchable and show_in_list."""

    internal_key = serializers.CharField(max_length=50, required=False)
    name = serializers.CharField(max_length=100, required=False)
    data_type = serializers.ChoiceField(choices=AttributeDataType.choices, required=False)
    options = serializers.ListField(child=serializers.CharField(max_length=200), required=False)
    required = serializers.BooleanField(required=False)  # type: ignore[assignment]
    is_active = serializers.BooleanField(required=False)
    unit = serializers.CharField(max_length=20, allow_blank=True, required=False)
    help_text = serializers.CharField(max_length=200, allow_blank=True, required=False)  # type: ignore[assignment]
    is_searchable = serializers.BooleanField(required=False)
    show_in_list = serializers.BooleanField(required=False)


class ReorderSerializer(serializers.Serializer[object]):
    ids = serializers.ListField(child=serializers.IntegerField(min_value=1), allow_empty=False)


class BrandSerializer(serializers.ModelSerializer[Brand]):
    class Meta:
        model = Brand
        fields = ["id", "name", "is_active"]


class BrandWriteSerializer(serializers.Serializer[object]):
    name = serializers.CharField(max_length=80, required=False)  # the column holds 80
    is_active = serializers.BooleanField(required=False)


class FieldDefinitionSerializer(serializers.Serializer[Any]):
    key = serializers.CharField()
    label = serializers.CharField()  # type: ignore[assignment]
    type = serializers.ChoiceField(choices=["text", "integer", "decimal", "boolean", "choice"])
    required = serializers.BooleanField()  # type: ignore[assignment]
    choices = serializers.ListField(child=serializers.CharField(), required=False)
    group = serializers.CharField(allow_null=True)
    in_key_specs = serializers.BooleanField()


class ItemSerializer(serializers.ModelSerializer[Item]):
    category_id = serializers.IntegerField(read_only=True)
    brand_id = serializers.IntegerField(read_only=True)
    brand_name = serializers.CharField(source="brand.name", read_only=True)
    image_url = serializers.SerializerMethodField()
    max_price = serializers.SerializerMethodField()  # the list price (B12.8)
    selling_price = serializers.SerializerMethodField()  # read-only alias of max_price during the transition
    key_specs = serializers.SerializerMethodField()  # retired (B11.3); {} until B13.4 removes it

    class Meta:
        model = Item
        fields = [
            "id",
            "sku",
            "name",
            "category_id",
            "brand_id",
            "brand_name",
            "description",
            "unit_of_measure",
            "status",
            "key_specs",
            "dynamic_attributes",
            "image_url",
            "show_on_website",
            "search_keywords",
            "max_price",
            "selling_price",
            "created_at",
            "updated_at",
        ]

    @extend_schema_field(OpenApiTypes.OBJECT)
    def get_key_specs(self, obj: Item) -> dict[str, Any]:
        return {}

    def get_image_url(self, obj: Item) -> str | None:
        return default_storage.url(obj.image) if obj.image else None

    def get_max_price(self, obj: Item) -> str | None:
        # BA and FS read the effective range of their working branch (B12.9): the view puts it in the context
        found = self.context.get("effective", {}).get(obj.pk)
        if found is not None:
            return money(found.max_price)
        try:
            return money(obj.price.max_price)
        except ObjectDoesNotExist:
            return None

    def get_selling_price(self, obj: Item) -> str | None:
        return self.get_max_price(obj)


class ItemWithCostSerializer(ItemSerializer):
    """The SA and WA variant: cost and the base range's minimum (until B13.6 makes ranges role-aware)."""

    average_cost = serializers.SerializerMethodField()
    min_price = serializers.SerializerMethodField()

    class Meta(ItemSerializer.Meta):
        fields = [*ItemSerializer.Meta.fields, "min_price", "average_cost"]

    def get_min_price(self, obj: Item) -> str | None:
        try:
            return money(obj.price.min_price)
        except ObjectDoesNotExist:
            return None

    def get_average_cost(self, obj: Item) -> str | None:
        try:
            return money(obj.cost.average_cost)
        except ObjectDoesNotExist:
            return None


class WarningSerializer(serializers.Serializer[object]):
    code = serializers.ChoiceField(choices=["duplicate_name_model"])
    message = serializers.CharField()
    item_id = serializers.IntegerField()


class ItemWithCostAndWarningsSerializer(ItemWithCostSerializer):
    warnings = WarningSerializer(many=True)

    class Meta(ItemWithCostSerializer.Meta):
        fields = [*ItemWithCostSerializer.Meta.fields, "warnings"]


class ItemWriteSerializer(serializers.Serializer[object]):
    """Create needs the required fields (checked by the service); PATCH sends any subset."""

    sku = serializers.CharField(max_length=40, required=False)
    name = serializers.CharField(max_length=200, required=False)
    category_id = serializers.IntegerField(min_value=1, required=False)
    brand_id = serializers.IntegerField(min_value=1, required=False)
    description = serializers.CharField(allow_blank=True, required=False)
    key_specs = serializers.DictField(required=False)
    dynamic_attributes = serializers.DictField(required=False)
    show_on_website = serializers.BooleanField(required=False)
    search_keywords = serializers.CharField(allow_blank=True, required=False)
    # Base price range (B12.8): checked as a pair by inventory.pricing (0 < min <= max). SA and WA only.
    min_price = serializers.DecimalField(max_digits=12, decimal_places=2, required=False)
    max_price = serializers.DecimalField(max_digits=12, decimal_places=2, required=False)

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        if "selling_price" in self.initial_data:
            raise serializers.ValidationError(
                {"selling_price": "selling_price is read-only now: send min_price and max_price."}
            )
        return attrs


class ItemQuerySerializer(serializers.Serializer[object]):
    q = serializers.CharField(required=False, allow_blank=True)
    status = serializers.ChoiceField(choices=ItemStatus.choices, required=False)
    category_id = serializers.IntegerField(required=False, min_value=1)
    brand_id = serializers.IntegerField(required=False, min_value=1)


STATUS_TARGETS = ["active", "discontinued"]


class StatusSerializer(serializers.Serializer[object]):
    status = serializers.ChoiceField(choices=STATUS_TARGETS)


class ImageSerializer(serializers.Serializer[object]):
    image = serializers.FileField()


class StockBalanceSerializer(serializers.ModelSerializer[StockBalance]):
    location_name = serializers.CharField(source="location.name")
    sku = serializers.CharField(source="item.sku")
    item_name = serializers.CharField(source="item.name")
    available = serializers.SerializerMethodField()
    low_stock = serializers.SerializerMethodField()

    class Meta:
        model = StockBalance
        fields = [
            "location_id",
            "location_name",
            "item_id",
            "sku",
            "item_name",
            "on_hand",
            "reserved",
            "available",
            "quarantined",
            "reorder_level",
            "low_stock",
        ]

    def get_available(self, obj: StockBalance) -> int:
        return obj.on_hand - obj.reserved

    def get_low_stock(self, obj: StockBalance) -> bool:
        return obj.reorder_level is not None and obj.on_hand - obj.reserved <= obj.reorder_level


class StockBalanceWithCostSerializer(StockBalanceSerializer):
    average_cost = serializers.SerializerMethodField()

    class Meta(StockBalanceSerializer.Meta):
        fields = [*StockBalanceSerializer.Meta.fields, "average_cost"]

    def get_average_cost(self, obj: StockBalance) -> str | None:
        try:
            return money(obj.item.cost.average_cost)
        except ObjectDoesNotExist:
            return None


class BranchAvailabilitySerializer(serializers.Serializer[object]):
    branch_id = serializers.IntegerField()
    branch_name = serializers.CharField()
    kind = serializers.ChoiceField(choices=["branch", "warehouse"])
    quantity = serializers.IntegerField(min_value=0)


class StockMovementSerializer(serializers.ModelSerializer[StockMovement]):
    location_name = serializers.CharField(source="location.name")
    sku = serializers.CharField(source="item.sku")
    item_name = serializers.CharField(source="item.name")
    actor_login_id = serializers.SerializerMethodField()

    class Meta:
        model = StockMovement
        fields = [
            "id",
            "created_at",
            "location_id",
            "location_name",
            "item_id",
            "sku",
            "item_name",
            "bucket",
            "quantity_delta",
            "balance_after",
            "movement_type",
            "source_type",
            "source_ref",
            "actor_login_id",
            "note",
        ]

    def get_actor_login_id(self, obj: StockMovement) -> str:
        return obj.actor.login_id if obj.actor else ""

"""Item, brand and stock shapes (contract schemas Item, ItemWithCost, ItemWrite, Brand, StockBalance).

Cost lives only in the `*WithCost` classes, which only the SA/WA-only endpoints use.
"""

from decimal import Decimal
from typing import Any

from django.core.exceptions import ObjectDoesNotExist
from django.core.files.storage import default_storage
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers

from inventory.category_services import display_name
from inventory.models import Attribute, AttributeDataType, Category, Item, ItemStatus, StockBalance
from inventory.services import money
from stock_ledger.models import StockMovement


class AttributeSerializer(serializers.ModelSerializer[Attribute]):
    is_locked = serializers.SerializerMethodField()  # B18.1: Name and Brand are built in
    locked_role = serializers.SerializerMethodField()

    def get_is_locked(self, obj: Attribute) -> bool:
        return bool(obj.locked_role)

    @extend_schema_field(serializers.ChoiceField(choices=["name", "brand"], allow_null=True))
    def get_locked_role(self, obj: Attribute) -> str | None:
        return obj.locked_role or None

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
            "is_locked",
            "locked_role",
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


class CategoryWriteSerializer(serializers.Serializer[object]):
    """CR11 (B17.3): a category is a name plus its attributes. Create takes `name` and optional `attributes`
    (the key is derived from the name and fixed); PATCH sends `name` and/or `is_active`."""

    name = serializers.CharField(max_length=50, required=False)
    is_active = serializers.BooleanField(required=False)
    attributes = AttributeWriteSerializer(many=True, required=False)


class ReorderSerializer(serializers.Serializer[object]):
    ids = serializers.ListField(child=serializers.IntegerField(min_value=1), allow_empty=False)


class ListColumnSerializer(serializers.Serializer[object]):
    key = serializers.CharField()
    name = serializers.CharField()
    data_type = serializers.ChoiceField(choices=AttributeDataType.choices)
    unit = serializers.CharField()
    value = serializers.JSONField(allow_null=True)


def list_columns(obj: Item, context: Any) -> list[dict[str, Any]]:
    """The value of each `show_in_list` attribute of the item's category, in display order (B13.13).

    The definitions are read once per request and kept in the serializer context.
    """
    by_category = context.get("_list_columns")
    if by_category is None:
        by_category = {}
        rows = Attribute.objects.filter(show_in_list=True, is_active=True).order_by("display_order", "id")
        for attribute in rows:
            by_category.setdefault(attribute.category_id, []).append(attribute)
        context["_list_columns"] = by_category
    values = obj.dynamic_attributes or {}
    return [
        {
            "key": a.internal_key,
            "name": a.name,
            "data_type": a.data_type,
            "unit": a.unit,
            "value": values.get(a.internal_key),
        }
        for a in by_category.get(obj.category_id, [])
    ]


class ItemSerializer(serializers.ModelSerializer[Item]):
    category_id = serializers.IntegerField(read_only=True)
    image_url = serializers.SerializerMethodField()
    max_price = serializers.SerializerMethodField()  # the list price (B12.8)
    min_price = serializers.SerializerMethodField()  # role-aware (B13.6): see `SHOW_MIN`; None until entered
    needs_minimum = serializers.SerializerMethodField()  # B13.17: priced but no minimum, so it cannot be sold
    selling_price = serializers.SerializerMethodField()  # read-only alias of max_price during the transition
    list_columns = serializers.SerializerMethodField()  # B13.13: the show_in_list attributes of the category
    brand = serializers.SerializerMethodField()  # B18.1: the locked Brand attribute, for convenience
    display_name = serializers.SerializerMethodField()  # B18.1: the typed Name shown with the Brand

    class Meta:
        model = Item
        fields = [
            "id",
            "sku",
            "name",
            "brand",
            "display_name",
            "category_id",
            "description",
            "unit_of_measure",
            "status",
            "dynamic_attributes",
            "image_url",
            "show_on_website",
            "search_keywords",
            "min_price",
            "max_price",
            "needs_minimum",
            "selling_price",
            "list_columns",
            "created_at",
            "updated_at",
        ]

    # B13.6 / M4: the minimum is shown only where the caller may see it: SA and WA the base range, BA and
    # FS the
    # effective range of their own working branch (the view puts `show_min` in the context). Never otherwise.
    SHOW_MIN = False

    def to_representation(self, instance: Item) -> Any:
        data = super().to_representation(instance)
        if not (self.SHOW_MIN or self.context.get("show_min")):
            data.pop("min_price", None)
        return data

    def _range(self, obj: Item) -> tuple[Decimal | None, Decimal] | None:
        found = self.context.get("effective", {}).get(obj.pk)
        if found is not None:
            return found.min_price, found.max_price
        try:
            return obj.price.min_price, obj.price.max_price
        except ObjectDoesNotExist:
            return None

    def get_image_url(self, obj: Item) -> str | None:
        return default_storage.url(obj.image) if obj.image else None

    def get_max_price(self, obj: Item) -> str | None:
        # BA and FS read the effective range of their working branch (B12.9): the view puts it in the context
        found = self._range(obj)
        return None if found is None else money(found[1])

    @extend_schema_field(OpenApiTypes.STR)
    def get_min_price(self, obj: Item) -> str | None:
        found = self._range(obj)
        return None if found is None else money(found[0])

    def get_needs_minimum(self, obj: Item) -> bool:
        found = self._range(obj)
        return found is not None and found[0] is None

    def get_selling_price(self, obj: Item) -> str | None:
        return self.get_max_price(obj)

    def get_brand(self, obj: Item) -> str | None:
        value = (obj.dynamic_attributes or {}).get("brand")
        return value if isinstance(value, str) and value else None

    def get_display_name(self, obj: Item) -> str:
        return display_name(obj.name, self.get_brand(obj))

    @extend_schema_field(ListColumnSerializer(many=True))
    def get_list_columns(self, obj: Item) -> list[dict[str, Any]]:
        return list_columns(obj, self.context)


class ItemWithCostSerializer(ItemSerializer):
    """The SA and WA variant: cost and the base range's minimum (only these two roles reach it)."""

    SHOW_MIN = True
    average_cost = serializers.SerializerMethodField()

    class Meta(ItemSerializer.Meta):
        fields = [*ItemSerializer.Meta.fields, "average_cost"]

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


RETIRED_ITEM_WRITE_FIELDS = {
    "name": "Send the name as dynamic_attributes.name (a built-in attribute of every category).",
    "description": "description is no longer part of the item form.",
    "show_on_website": "show_on_website is no longer part of the item form.",
    "search_keywords": "search_keywords is no longer part of the item form.",
    "key_specs": "key_specs is retired: send dynamic_attributes.",
    "selling_price": "selling_price is read-only now: send min_price and max_price.",
    "brand_id": "The brand is an attribute now: send it in dynamic_attributes.",
}


class ItemWriteSerializer(serializers.Serializer[object]):
    """The item form (B13.20, B13.21): a category, its attribute values and the price range, nothing else.

    Create needs the category (checked by the service); PATCH sends any subset. The name is derived by the
    server. The brand is an ordinary attribute (B14.3). A retired field is refused with a message naming it,
    never silently dropped.
    """

    sku = serializers.CharField(max_length=40, required=False)
    category_id = serializers.IntegerField(min_value=1, required=False)
    dynamic_attributes = serializers.DictField(required=False)
    # Base price range (B12.8): checked as a pair by inventory.pricing (0 < min <= max). SA and WA only.
    min_price = serializers.DecimalField(max_digits=12, decimal_places=2, required=False)
    max_price = serializers.DecimalField(max_digits=12, decimal_places=2, required=False)

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        retired = {k: v for k, v in RETIRED_ITEM_WRITE_FIELDS.items() if k in self.initial_data}
        if retired:
            raise serializers.ValidationError(retired)
        return attrs


class ItemQuerySerializer(serializers.Serializer[object]):
    q = serializers.CharField(required=False, allow_blank=True)
    status = serializers.ChoiceField(choices=ItemStatus.choices, required=False)
    category_id = serializers.IntegerField(required=False, min_value=1)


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
    location_id = serializers.IntegerField()  # B17.6 (CR15): same as `branch_id`
    location_name = serializers.CharField()  # B17.6 (CR15): same as `branch_name`
    kind = serializers.ChoiceField(choices=["branch", "warehouse"])
    quantity = serializers.IntegerField(min_value=0)
    max_price = serializers.CharField(allow_null=True)  # B14.7: the location's maximum (list) price, no range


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

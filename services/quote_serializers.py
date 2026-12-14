"""Request and response shapes for quotes (BSV1.4). A quote is customer-facing: it never carries cost,
vendor fee or margin."""

from typing import Any

from rest_framework import serializers

from services import quotes
from services.models import ApprovalMethod, QuoteLineType, QuoteState, ServiceQuote, ServiceQuoteLine

MAX_LINES = 100


class QuoteLineInputSerializer(serializers.Serializer[object]):
    line_type = serializers.ChoiceField(choices=QuoteLineType.choices)
    description = serializers.CharField(max_length=300)
    quantity = serializers.IntegerField(min_value=1, max_value=100000)
    unit_price = serializers.DecimalField(
        max_digits=9, decimal_places=2, help_text="Negative only on a discount line."
    )
    item_id = serializers.IntegerField(min_value=1, required=False, allow_null=True)
    taxable = serializers.BooleanField(required=False, default=True)
    is_discount = serializers.BooleanField(required=False, default=False)
    discount_reason = serializers.CharField(max_length=200, required=False, allow_blank=True, default="")

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        if attrs["is_discount"]:
            if attrs["unit_price"] >= 0:
                raise serializers.ValidationError({"unit_price": "A discount line has a negative price."})
            if not attrs["discount_reason"].strip():
                raise serializers.ValidationError({"discount_reason": "Give the reason for the discount."})
        elif attrs["unit_price"] < 0:
            raise serializers.ValidationError(
                {"unit_price": "Only a discount line may be negative. Mark it as a discount."}
            )
        return attrs


class QuoteCreateSerializer(serializers.Serializer[object]):
    reason = serializers.CharField(max_length=300, required=False, allow_blank=True)
    valid_until = serializers.DateField(required=False, allow_null=True)
    no_charge = serializers.BooleanField(required=False)
    lines = QuoteLineInputSerializer(many=True, required=False)

    def validate_lines(self, value: list[dict[str, Any]]) -> list[dict[str, Any]]:
        if len(value) > MAX_LINES:
            raise serializers.ValidationError(f"Use at most {MAX_LINES} lines.")
        return value


class QuoteUpdateSerializer(QuoteCreateSerializer):
    pass


class QuoteApproveSerializer(serializers.Serializer[object]):
    approved_by_name = serializers.CharField(max_length=120, help_text="The person who approved.")
    method = serializers.ChoiceField(choices=ApprovalMethod.choices)
    note = serializers.CharField(max_length=300, required=False, allow_blank=True)


class QuoteDeclineSerializer(serializers.Serializer[object]):
    reason = serializers.CharField(max_length=300)


class QuoteLineSerializer(serializers.ModelSerializer[ServiceQuoteLine]):
    item_id = serializers.IntegerField(allow_null=True)

    class Meta:
        model = ServiceQuoteLine
        fields = [  # noqa: RUF012
            "id",
            "line_type",
            "description",
            "quantity",
            "unit_price",
            "line_total",
            "item_id",
            "taxable",
            "is_discount",
            "discount_reason",
        ]
        read_only_fields = fields


class QuoteSerializer(serializers.Serializer[Any]):
    id = serializers.IntegerField()
    number = serializers.CharField()
    job_id = serializers.IntegerField()
    revision = serializers.IntegerField()
    state = serializers.ChoiceField(choices=QuoteState.choices)
    is_current = serializers.SerializerMethodField()
    expired = serializers.SerializerMethodField()
    reason = serializers.CharField(allow_blank=True)
    no_charge = serializers.BooleanField()
    subtotal = serializers.DecimalField(max_digits=12, decimal_places=2)
    tax = serializers.DecimalField(max_digits=12, decimal_places=2)
    total = serializers.DecimalField(max_digits=12, decimal_places=2)
    valid_until = serializers.DateField(allow_null=True)
    created_by_name = serializers.CharField(source="created_by.full_name")
    created_at = serializers.DateTimeField()
    issued_at = serializers.DateTimeField(allow_null=True)
    approved_by_name = serializers.CharField(allow_blank=True)
    approval_method = serializers.CharField(allow_blank=True)
    approval_recorded_by_name = serializers.SerializerMethodField()
    approved_at = serializers.DateTimeField(allow_null=True)
    approval_note = serializers.CharField(allow_blank=True)
    lines = QuoteLineSerializer(many=True)

    def get_is_current(self, obj: ServiceQuote) -> bool:
        return obj.pk == self.context.get("current_id")

    def get_expired(self, obj: ServiceQuote) -> bool:
        return quotes.is_expired(obj)

    def get_approval_recorded_by_name(self, obj: ServiceQuote) -> str | None:
        return obj.approval_recorded_by.full_name if obj.approval_recorded_by is not None else None

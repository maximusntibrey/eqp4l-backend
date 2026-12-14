"""Services serializers (BSV1.1 onward). Money is a 2-place decimal string."""

from rest_framework import serializers

from services.models import ServiceSettings


class ServiceSettingsSerializer(serializers.ModelSerializer[ServiceSettings]):
    enabled = serializers.BooleanField(read_only=True)

    class Meta:
        model = ServiceSettings
        fields = [
            "enabled",
            "tolerance_percent",
            "tax_enabled",
            "tax_rate",
            "quote_validity_days",
            "verbal_approval_threshold",
            "abandoned_days",
            "updated_at",
        ]
        read_only_fields = ["updated_at"]


class ServiceSettingsUpdateSerializer(serializers.Serializer[object]):
    tolerance_percent = serializers.DecimalField(
        max_digits=5, decimal_places=2, min_value=0, max_value=100, required=False
    )
    tax_enabled = serializers.BooleanField(required=False)
    tax_rate = serializers.DecimalField(
        max_digits=5, decimal_places=2, min_value=0, max_value=100, required=False
    )
    quote_validity_days = serializers.IntegerField(min_value=1, max_value=365, required=False)
    verbal_approval_threshold = serializers.DecimalField(
        max_digits=12, decimal_places=2, min_value=0, required=False
    )
    abandoned_days = serializers.IntegerField(min_value=1, max_value=3650, required=False)

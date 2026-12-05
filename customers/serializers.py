from rest_framework import serializers

from customers.models import Customer


class CustomerSerializer(serializers.ModelSerializer[Customer]):
    reference = serializers.CharField(read_only=True)

    class Meta:
        model = Customer
        fields = [
            "id",
            "reference",
            "name",
            "phone",
            "email",
            "consent_text",
            "consent_at",
            "created_at",
            "updated_at",
        ]


class CustomerUpdateSerializer(serializers.Serializer[object]):
    name = serializers.CharField(max_length=200, required=False)
    email = serializers.EmailField(required=False, allow_blank=True)


class CustomerSummarySerializer(serializers.Serializer[object]):
    sales_count = serializers.IntegerField()
    lifetime_spend = serializers.CharField()
    average_sale = serializers.CharField()
    first_purchase_at = serializers.DateTimeField(allow_null=True)
    last_purchase_at = serializers.DateTimeField(allow_null=True)
    branches_used = serializers.ListField(child=serializers.CharField())

"""Request and response shapes for service customers, service types and jobs (BSV1.2, BSV1.3)."""

from typing import Any

from rest_framework import serializers

from customers.models import Customer
from roles import constants as c
from services import money
from services.models import (
    JobStatus,
    Priority,
    ProviderType,
    ServiceJob,
    ServiceTimelineEntry,
    ServiceType,
)
from services.state_machine import allowed_targets

JOB_STATUS = [(s.value, s.value) for s in JobStatus]


class ServiceCustomerSerializer(serializers.Serializer[Any]):
    id = serializers.IntegerField()
    reference = serializers.CharField()
    name = serializers.CharField()
    phone = serializers.CharField()
    email = serializers.CharField(allow_blank=True)
    address = serializers.SerializerMethodField()
    notes = serializers.SerializerMethodField()
    archived = serializers.SerializerMethodField()
    created_at = serializers.DateTimeField()
    updated_at = serializers.DateTimeField()

    def _profile(self, obj: Customer) -> Any:
        return getattr(obj, "service_profile", None)

    def _hidden(self, obj: Customer) -> bool:
        """Private details withheld from this reader (a branch that only linked the customer by phone)."""
        return obj.pk in self.context.get("hidden_ids", ())

    def to_representation(self, instance: Customer) -> dict[str, Any]:
        data = dict(super().to_representation(instance))
        if self._hidden(instance):
            data["email"] = ""
        return data

    def get_address(self, obj: Customer) -> str:
        p = self._profile(obj)
        return str(p.address) if p and not self._hidden(obj) else ""

    def get_notes(self, obj: Customer) -> str:
        p = self._profile(obj)
        return str(p.notes) if p and not self._hidden(obj) else ""

    def get_archived(self, obj: Customer) -> bool:
        p = self._profile(obj)
        return bool(p and p.archived_at)


class ServiceCustomerCreateSerializer(serializers.Serializer[object]):
    name = serializers.CharField(max_length=200)
    phone = serializers.CharField(max_length=30)
    email = serializers.CharField(max_length=254, required=False, allow_blank=True)
    address = serializers.CharField(max_length=300, required=False, allow_blank=True)
    notes = serializers.CharField(max_length=2000, required=False, allow_blank=True)
    consent_text = serializers.CharField(max_length=2000, required=False, allow_blank=True)
    use_existing = serializers.BooleanField(
        required=False, default=False, help_text="Use the customer with this phone number if there is one."
    )


class ServiceCustomerUpdateSerializer(serializers.Serializer[object]):
    name = serializers.CharField(max_length=200, required=False)
    email = serializers.EmailField(required=False, allow_blank=True)
    address = serializers.CharField(max_length=300, required=False, allow_blank=True)
    notes = serializers.CharField(max_length=2000, required=False, allow_blank=True)
    archived = serializers.BooleanField(required=False)


class ServiceTypeSerializer(serializers.ModelSerializer[ServiceType]):
    class Meta:
        model = ServiceType
        fields = [  # noqa: RUF012
            "id",
            "name",
            "description",
            "default_warranty_days",
            "is_active",
            "suggested_min",
            "suggested_max",
            "taxable",
            "min_deposit_percent",
        ]
        read_only_fields = fields


class ServiceTypeCreateSerializer(serializers.Serializer[object]):
    name = serializers.CharField(max_length=60)
    description = serializers.CharField(max_length=300, required=False, allow_blank=True)
    default_warranty_days = serializers.IntegerField(min_value=0, max_value=3650, required=False)
    is_active = serializers.BooleanField(required=False)
    suggested_min = serializers.DecimalField(
        min_value=0, required=False, allow_null=True, max_digits=12, decimal_places=2
    )
    suggested_max = serializers.DecimalField(
        min_value=0, required=False, allow_null=True, max_digits=12, decimal_places=2
    )
    taxable = serializers.BooleanField(required=False)
    min_deposit_percent = serializers.DecimalField(
        max_digits=5, decimal_places=2, min_value=0, max_value=100, required=False
    )


class ServiceTypeUpdateSerializer(ServiceTypeCreateSerializer):
    name = serializers.CharField(max_length=60, required=False)


class JobCustomerSerializer(serializers.Serializer[Any]):
    id = serializers.IntegerField()
    reference = serializers.CharField()
    name = serializers.CharField()
    phone = serializers.CharField()


class TimelineEntrySerializer(serializers.ModelSerializer[ServiceTimelineEntry]):
    actor_name = serializers.CharField(source="actor.full_name", read_only=True)

    class Meta:
        model = ServiceTimelineEntry
        fields = [  # noqa: RUF012
            "id",
            "kind",
            "from_status",
            "to_status",
            "reason",
            "data",
            "actor_name",
            "actor_role",
            "created_at",
        ]
        read_only_fields = fields


class ServiceJobSerializer(serializers.Serializer[Any]):
    id = serializers.IntegerField()
    reference = serializers.CharField()
    location_id = serializers.IntegerField()
    location_name = serializers.CharField(source="location.name")
    customer = JobCustomerSerializer()
    service_type_id = serializers.IntegerField()
    service_type_name = serializers.CharField(source="service_type.name")
    device_description = serializers.CharField()
    device_brand = serializers.CharField(allow_blank=True)
    device_model = serializers.CharField(allow_blank=True)
    accessories = serializers.CharField(allow_blank=True)
    intake_condition = serializers.CharField(allow_blank=True)
    password_held = serializers.BooleanField()
    fault_reported = serializers.CharField()
    diagnosis = serializers.CharField(allow_blank=True)
    priority = serializers.ChoiceField(choices=Priority.choices)
    expected_ready_date = serializers.DateField(allow_null=True)
    provider_type = serializers.ChoiceField(choices=[*ProviderType.choices, ("", "")])
    technician_id = serializers.IntegerField(allow_null=True)
    technician_name = serializers.SerializerMethodField()
    vendor_id = serializers.IntegerField(allow_null=True)
    vendor_name = serializers.SerializerMethodField()
    status = serializers.ChoiceField(choices=JOB_STATUS)
    version = serializers.IntegerField()
    ready_at = serializers.DateTimeField(allow_null=True)
    collected_at = serializers.DateTimeField(allow_null=True)
    collector_name = serializers.CharField(allow_blank=True)
    warranty_days = serializers.IntegerField(allow_null=True)
    warranty_expires_on = serializers.DateField(allow_null=True)
    charge = serializers.SerializerMethodField()
    paid_total = serializers.SerializerMethodField()
    balance = serializers.SerializerMethodField()
    allowed_transitions = serializers.SerializerMethodField()
    created_at = serializers.DateTimeField()
    updated_at = serializers.DateTimeField()

    def get_technician_name(self, obj: ServiceJob) -> str | None:
        return obj.technician.full_name if obj.technician is not None else None

    def get_vendor_name(self, obj: ServiceJob) -> str | None:
        return obj.vendor.name if obj.vendor is not None else None

    def get_charge(self, obj: ServiceJob) -> str:
        return str(money.charge(obj))

    def get_paid_total(self, obj: ServiceJob) -> str:
        return str(money.net_paid(obj))

    def get_balance(self, obj: ServiceJob) -> str:
        return str(money.balance(obj))

    def get_allowed_transitions(self, obj: ServiceJob) -> list[str]:
        return [str(t) for t in allowed_targets(obj, self.context.get("role"))]


COST_ROLES = frozenset({c.SUPER_ADMIN, c.WAREHOUSE_ADMIN, c.BRANCH_ADMIN})  # plan section 6, decision 11
OTHER_COST_ROLES = frozenset({c.SUPER_ADMIN, c.WAREHOUSE_ADMIN})  # plan 3.8: job cost lines, SA and WA


class JobCostSerializer(serializers.Serializer[Any]):
    parts_cost = serializers.CharField()
    vendor_fee = serializers.CharField()
    other_costs = serializers.CharField(required=False)
    total_cost = serializers.CharField()
    margin = serializers.CharField()


class ServiceJobDetailSerializer(ServiceJobSerializer):
    timeline = TimelineEntrySerializer(many=True, read_only=True)
    cost = serializers.SerializerMethodField()

    def get_cost(self, obj: ServiceJob) -> dict[str, str] | None:
        """Role-gated (BSV1.7): Super Admin and Warehouse Admin see everything; a Branch Admin sees parts,
        vendor fees, total and margin of own-branch jobs (scope already limits them to those) but not the
        job cost lines; Front Staff and every other role get no `cost` key at all."""
        role = self.context.get("role")
        if role not in COST_ROLES:
            return None
        figures = {k: str(v) for k, v in money.cost_summary(obj).items()}
        if role not in OTHER_COST_ROLES:
            figures.pop("other_costs")
        return figures

    def to_representation(self, instance: ServiceJob) -> dict[str, Any]:
        data = dict(super().to_representation(instance))
        if data.get("cost") is None:
            data.pop("cost", None)
        return data


class JobFieldsMixin(serializers.Serializer[object]):
    device_description = serializers.CharField(max_length=300)
    device_brand = serializers.CharField(max_length=80, required=False, allow_blank=True)
    device_model = serializers.CharField(max_length=80, required=False, allow_blank=True)
    accessories = serializers.CharField(max_length=1000, required=False, allow_blank=True)
    intake_condition = serializers.CharField(max_length=1000, required=False, allow_blank=True)
    password_held = serializers.BooleanField(required=False)
    fault_reported = serializers.CharField(max_length=2000)
    diagnosis = serializers.CharField(max_length=2000, required=False, allow_blank=True)
    priority = serializers.ChoiceField(choices=Priority.choices, required=False)
    expected_ready_date = serializers.DateField(required=False, allow_null=True)


class ProviderFieldsMixin(serializers.Serializer[object]):
    provider_type = serializers.ChoiceField(choices=ProviderType.choices, required=False)
    technician_id = serializers.IntegerField(min_value=1, required=False, allow_null=True)
    vendor_id = serializers.IntegerField(min_value=1, required=False, allow_null=True)


class ServiceJobCreateSerializer(JobFieldsMixin, ProviderFieldsMixin):
    customer_id = serializers.IntegerField(min_value=1)
    service_type_id = serializers.IntegerField(min_value=1)
    location_id = serializers.IntegerField(min_value=1, required=False)
    item_id = serializers.IntegerField(min_value=1, required=False)


class ServiceJobUpdateSerializer(JobFieldsMixin, ProviderFieldsMixin):
    version = serializers.IntegerField(min_value=1)
    provider_reason = serializers.CharField(max_length=300, required=False, allow_blank=True)

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        for name, field in self.fields.items():
            if name != "version":
                field.required = False


class TransitionSerializer(serializers.Serializer[object]):
    target = serializers.ChoiceField(choices=JOB_STATUS)
    version = serializers.IntegerField(min_value=1)
    reason = serializers.CharField(max_length=300, required=False, allow_blank=True, default="")
    payload = serializers.DictField(required=False, default=dict)

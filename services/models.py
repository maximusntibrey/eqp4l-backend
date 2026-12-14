"""Services module data model (BSV1.1, CR16; docs/SERVICES_MODULE_PLAN.md section 3).

Additive only: new tables, no change to an existing one. Money is `Decimal` GHS with 2 places. Payments,
quote revisions' lines once issued, timeline entries and invoices are never edited: the payment, timeline
and invoice tables are append-only (model layer, database trigger, role grants), and an issued quote is frozen
by the service layer. Nothing is hard-deleted: customers, jobs, vendors and payments are archived or reversed.

Totals (paid, balance, margin) are derived from the lines and ledgers (`services.money`), never stored as
editable fields.
"""

from decimal import Decimal

from django.conf import settings
from django.db import models
from django.db.models.functions import Lower
from django.utils import timezone

from config.append_only import AppendOnlyModel
from config.dbutils import choice_check

USER = settings.AUTH_USER_MODEL


class Series(models.TextChoices):
    """Number series (plan section 3): SJ jobs, SR receipts, SI invoices, VP vendor payments.

    Quote revisions are numbered from their job: SQ-<job number>-<revision>."""

    JOB = "job"
    RECEIPT = "receipt"
    INVOICE = "invoice"
    VENDOR_PAYMENT = "vendor_payment"


class ServiceCounter(models.Model):
    """One row per series, locked with `select_for_update` while a number is issued (gap-free)."""

    series = models.CharField(max_length=20, unique=True, choices=Series.choices)
    last_number = models.BigIntegerField(default=0)


class ServiceSettings(models.Model):
    """The single settings row (plan 3.12). Super Admin only; every change is audited."""

    tolerance_percent = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal("10.00"))
    tax_enabled = models.BooleanField(default=False)
    tax_rate = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal("0.00"))
    quote_validity_days = models.PositiveIntegerField(default=14)
    # Verbal approval is allowed only at or under this total; 0 switches it off (OQ-BSV1-1).
    verbal_approval_threshold = models.DecimalField(default=Decimal("0.00"), max_digits=12, decimal_places=2)
    abandoned_days = models.PositiveIntegerField(default=90)
    updated_at = models.DateTimeField(auto_now=True)
    updated_by = models.ForeignKey(USER, null=True, blank=True, on_delete=models.PROTECT, related_name="+")

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(tolerance_percent__gte=0, tolerance_percent__lte=100),
                name="service_settings_tolerance_range",
            ),
            models.CheckConstraint(
                condition=models.Q(tax_rate__gte=0, tax_rate__lte=100), name="service_settings_tax_range"
            ),
            models.CheckConstraint(
                condition=models.Q(verbal_approval_threshold__gte=0), name="service_settings_verbal_non_neg"
            ),
        ]


class ServiceType(models.Model):
    """Catalogue of service kinds (plan 3.2). Ranges are guidance only and never enforced."""

    name = models.CharField(max_length=60)
    description = models.CharField(max_length=300, blank=True, default="")
    default_warranty_days = models.PositiveIntegerField(default=0)
    is_active = models.BooleanField(default=True)
    suggested_min = models.DecimalField(null=True, blank=True, max_digits=12, decimal_places=2)
    suggested_max = models.DecimalField(null=True, blank=True, max_digits=12, decimal_places=2)
    taxable = models.BooleanField(default=True)
    min_deposit_percent = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal("0.00"))
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(Lower("name"), name="service_types_unique_name_ci"),
            models.CheckConstraint(
                condition=models.Q(min_deposit_percent__gte=0, min_deposit_percent__lte=100),
                name="service_types_deposit_range",
            ),
            models.CheckConstraint(
                condition=models.Q(suggested_min__isnull=True)
                | models.Q(suggested_max__isnull=True)
                | models.Q(suggested_min__lte=models.F("suggested_max")),
                name="service_types_range_order",
            ),
        ]


class ServiceCustomerProfile(models.Model):
    """What services adds to the shared sales customer (`customers.Customer`, owner decision 7): address,
    notes and the archive flag. One row per customer, created on first use."""

    customer = models.OneToOneField(
        "customers.Customer", on_delete=models.PROTECT, related_name="service_profile"
    )
    address = models.CharField(max_length=300, blank=True, default="")
    notes = models.TextField(blank=True, default="")
    archived_at = models.DateTimeField(null=True, blank=True)


class ServiceCustomerBranch(models.Model):
    """The branches where a customer was registered or served for services: decides which branch staff see
    the customer (Branch Admin and Front Staff see only these, plus customers of their own branch's sales)."""

    customer = models.ForeignKey("customers.Customer", on_delete=models.PROTECT, related_name="+")
    location = models.ForeignKey("branches.Location", on_delete=models.PROTECT, related_name="+")
    first_seen_at = models.DateTimeField(default=timezone.now)
    # False when the branch linked an existing customer by phone (`use_existing`): that branch then sees the
    # name only, never the email, address or notes (OQ-BSV1-2).
    details_visible = models.BooleanField(default=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["customer", "location"], name="service_customer_branch_unique")
        ]


class Vendor(models.Model):
    """An outside repair company (plan 3.3). One record per company, shared by branches."""

    name = models.CharField(max_length=120)
    contact_person = models.CharField(max_length=120, blank=True, default="")
    phone = models.CharField(max_length=30, blank=True, default="")
    email = models.EmailField(blank=True, default="")
    address = models.CharField(max_length=300, blank=True, default="")
    specialties = models.JSONField(default=list, blank=True)
    payment_terms = models.CharField(max_length=200, blank=True, default="")
    payment_terms_days = models.PositiveIntegerField(null=True, blank=True)
    notes = models.TextField(blank=True, default="")
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(default=timezone.now)
    created_by = models.ForeignKey(USER, null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [models.UniqueConstraint(Lower("name"), name="vendors_unique_name_ci")]


class VendorBranchPreference(models.Model):
    """Per branch: whether the vendor is preferred and the branch's own note (plan 3.3)."""

    vendor = models.ForeignKey(Vendor, on_delete=models.PROTECT, related_name="branch_preferences")
    location = models.ForeignKey("branches.Location", on_delete=models.PROTECT, related_name="+")
    preferred = models.BooleanField(default=False)
    note = models.CharField(max_length=300, blank=True, default="")

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["vendor", "location"], name="vendor_branch_pref_unique")
        ]


class JobStatus(models.TextChoices):
    RECEIVED = "received"
    DIAGNOSING = "diagnosing"
    QUOTED = "quoted"
    APPROVED = "approved"
    IN_PROGRESS = "in_progress"
    AT_VENDOR = "at_vendor"
    READY = "ready"
    COLLECTED = "collected"
    DECLINED = "declined"
    CANCELLED = "cancelled"
    ABANDONED = "abandoned"
    UNREPAIRABLE = "unrepairable"


TERMINAL_STATUSES = frozenset(
    {
        JobStatus.COLLECTED,
        JobStatus.DECLINED,
        JobStatus.CANCELLED,
        JobStatus.ABANDONED,
        JobStatus.UNREPAIRABLE,
    }
)


class ProviderType(models.TextChoices):
    IN_HOUSE = "in_house"
    VENDOR = "vendor"


class Priority(models.TextChoices):
    NORMAL = "normal"
    URGENT = "urgent"


class ServiceJob(models.Model):
    """One service job (plan 3.4). `number` is the gap-free sequence behind `SJ-0001`."""

    number = models.BigIntegerField(unique=True)
    location = models.ForeignKey("branches.Location", on_delete=models.PROTECT, related_name="+")
    customer = models.ForeignKey("customers.Customer", on_delete=models.PROTECT, related_name="service_jobs")
    service_type = models.ForeignKey(ServiceType, on_delete=models.PROTECT, related_name="+")
    created_by = models.ForeignKey(USER, on_delete=models.PROTECT, related_name="+")
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(auto_now=True)

    device_description = models.CharField(max_length=300)
    device_brand = models.CharField(max_length=80, blank=True, default="")
    device_model = models.CharField(max_length=80, blank=True, default="")
    accessories = models.TextField(blank=True, default="")
    intake_condition = models.TextField(blank=True, default="")
    password_held = models.BooleanField(default=False)  # a flag only: a password or PIN is never stored
    item = models.ForeignKey(
        "inventory.Item", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    fault_reported = models.TextField()
    diagnosis = models.TextField(blank=True, default="")
    priority = models.CharField(max_length=10, choices=Priority.choices, default=Priority.NORMAL)
    expected_ready_date = models.DateField(null=True, blank=True)

    provider_type = models.CharField(max_length=10, choices=ProviderType.choices, blank=True, default="")
    technician = models.ForeignKey(USER, null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    vendor = models.ForeignKey(Vendor, null=True, blank=True, on_delete=models.PROTECT, related_name="+")

    status = models.CharField(max_length=20, choices=JobStatus.choices, default=JobStatus.RECEIVED)
    version = models.PositiveIntegerField(default=1)  # optimistic check: every change adds one
    ready_at = models.DateTimeField(null=True, blank=True)
    collected_at = models.DateTimeField(null=True, blank=True)
    collector_name = models.CharField(max_length=120, blank=True, default="")
    warranty_days = models.PositiveIntegerField(null=True, blank=True)
    warranty_expires_on = models.DateField(null=True, blank=True)
    parent_job = models.ForeignKey("self", null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    warranty_return = models.BooleanField(default=False)

    class Meta:
        constraints = [
            choice_check("status", JobStatus, "service_jobs_status_valid"),
            choice_check("priority", Priority, "service_jobs_priority_valid"),
            models.CheckConstraint(
                condition=models.Q(provider_type="") | models.Q(provider_type__in=["in_house", "vendor"]),
                name="service_jobs_provider_valid",
            ),
            models.CheckConstraint(
                condition=models.Q(provider_type="in_house", vendor__isnull=True)
                | models.Q(provider_type="vendor", technician__isnull=True)
                | models.Q(provider_type="", technician__isnull=True, vendor__isnull=True),
                name="service_jobs_one_provider",
            ),
        ]
        indexes = [models.Index(fields=["location", "status"], name="service_jobs_loc_status")]

    @property
    def reference(self) -> str:
        return f"SJ-{self.number:04d}"


class QuoteState(models.TextChoices):
    DRAFT = "draft"
    ISSUED = "issued"
    APPROVED = "approved"
    DECLINED = "declined"
    SUPERSEDED = "superseded"


class ApprovalMethod(models.TextChoices):
    IN_PERSON = "in_person"
    PHONE = "phone"
    MESSAGE = "message"
    WRITTEN = "written"
    WALK_IN_VERBAL = "walk_in_verbal"


class ServiceQuote(models.Model):
    """One quote revision (plan 3.5). Frozen once issued; totals are stored on issue as a snapshot."""

    job = models.ForeignKey(ServiceJob, on_delete=models.PROTECT, related_name="quotes")
    revision = models.PositiveIntegerField()
    state = models.CharField(max_length=12, choices=QuoteState.choices, default=QuoteState.DRAFT)
    reason = models.CharField(max_length=300, blank=True, default="")
    no_charge = models.BooleanField(default=False)
    subtotal = models.DecimalField(default=Decimal("0.00"), max_digits=12, decimal_places=2)
    tax = models.DecimalField(default=Decimal("0.00"), max_digits=12, decimal_places=2)
    total = models.DecimalField(default=Decimal("0.00"), max_digits=12, decimal_places=2)
    valid_until = models.DateField(null=True, blank=True)
    created_by = models.ForeignKey(USER, on_delete=models.PROTECT, related_name="+")
    created_at = models.DateTimeField(default=timezone.now)
    issued_at = models.DateTimeField(null=True, blank=True)
    approved_by_name = models.CharField(max_length=120, blank=True, default="")
    approval_method = models.CharField(max_length=20, choices=ApprovalMethod.choices, blank=True, default="")
    approval_recorded_by = models.ForeignKey(
        USER, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    approved_at = models.DateTimeField(null=True, blank=True)
    approval_note = models.CharField(max_length=300, blank=True, default="")

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["job", "revision"], name="service_quotes_unique_revision"),
            choice_check("state", QuoteState, "service_quotes_state_valid"),
            models.CheckConstraint(condition=models.Q(total__gte=0), name="service_quotes_total_non_neg"),
        ]

    @property
    def number(self) -> str:
        return f"SQ-{self.job.number:04d}-{self.revision}"


class QuoteLineType(models.TextChoices):
    LABOUR = "labour"
    PART = "part"
    VENDOR_FEE = "vendor_fee_passthrough"
    OTHER = "other"


class ServiceQuoteLine(models.Model):
    quote = models.ForeignKey(ServiceQuote, on_delete=models.PROTECT, related_name="lines")
    line_type = models.CharField(max_length=30, choices=QuoteLineType.choices)
    description = models.CharField(max_length=300)
    quantity = models.PositiveIntegerField(default=1)
    unit_price = models.DecimalField(
        max_digits=12, decimal_places=2
    )  # negative only on a discount line, which needs a reason
    line_total = models.DecimalField(max_digits=12, decimal_places=2)
    item = models.ForeignKey(
        "inventory.Item", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    taxable = models.BooleanField(default=True)
    is_discount = models.BooleanField(default=False)
    discount_reason = models.CharField(max_length=200, blank=True, default="")

    class Meta:
        constraints = [choice_check("line_type", QuoteLineType, "service_quote_lines_type_valid")]


class ServiceJobPart(models.Model):
    """A part issued from stock to a job (plan 3.6). Issue and return go through the stock service."""

    job = models.ForeignKey(ServiceJob, on_delete=models.PROTECT, related_name="parts")
    item = models.ForeignKey("inventory.Item", on_delete=models.PROTECT, related_name="+")
    location = models.ForeignKey("branches.Location", on_delete=models.PROTECT, related_name="+")
    quantity = models.PositiveIntegerField()
    returned_quantity = models.PositiveIntegerField(default=0)
    unit_cost = models.DecimalField(max_digits=12, decimal_places=4)  # average cost snapshot at issue
    # False: the item had no cost row at issue, so unit_cost 0 is a placeholder.
    cost_known = models.BooleanField(default=True)
    issued_by = models.ForeignKey(USER, on_delete=models.PROTECT, related_name="+")
    issued_at = models.DateTimeField(default=timezone.now)
    written_off_reason = models.CharField(max_length=200, blank=True, default="")

    class Meta:
        constraints = [
            models.CheckConstraint(condition=models.Q(quantity__gte=1), name="service_parts_qty_positive"),
            models.CheckConstraint(
                condition=models.Q(returned_quantity__lte=models.F("quantity")),
                name="service_parts_return_le_qty",
            ),
        ]


class ServicePartReturn(models.Model):
    """One return of an issued part to stock (BSV1.6). Its id is the ledger line of the return movement, so a
    part can come back in several steps and each step posts exactly once."""

    part = models.ForeignKey(ServiceJobPart, on_delete=models.PROTECT, related_name="returns")
    quantity = models.PositiveIntegerField()
    reason = models.CharField(max_length=200, blank=True, default="")
    returned_by = models.ForeignKey(USER, on_delete=models.PROTECT, related_name="+")
    returned_at = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=models.Q(quantity__gte=1), name="service_part_returns_positive")
        ]
        ordering = ["returned_at", "id"]


class HandoffOutcome(models.TextChoices):
    REPAIRED = "repaired"
    UNREPAIRABLE = "unrepairable"
    RETURNED_UNREPAIRED = "returned_unrepaired"
    CANCELLED = "cancelled"
    LOST_OR_DAMAGED = "lost_or_damaged"


class FeeStatus(models.TextChoices):
    UNPRICED = "unpriced"
    AGREED = "agreed"
    PAYABLE = "payable"
    PART_PAID = "part_paid"
    PAID = "paid"
    DISPUTED = "disputed"
    WAIVED = "waived"


class VendorHandoff(models.Model):
    """One send-out of a customer's device to a vendor (plan 3.7)."""

    job = models.ForeignKey(ServiceJob, on_delete=models.PROTECT, related_name="handoffs")
    vendor = models.ForeignKey(Vendor, on_delete=models.PROTECT, related_name="handoffs")
    sent_at = models.DateTimeField(default=timezone.now)
    sent_by = models.ForeignKey(USER, on_delete=models.PROTECT, related_name="+")
    expected_back_on = models.DateField(null=True, blank=True)
    vendor_quote_amount = models.DecimalField(null=True, blank=True, max_digits=12, decimal_places=2)
    agreed_fee = models.DecimalField(null=True, blank=True, max_digits=12, decimal_places=2)
    received_back_at = models.DateTimeField(null=True, blank=True)
    received_by = models.ForeignKey(USER, null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    condition_on_return = models.CharField(max_length=200, blank=True, default="")
    vendor_reference = models.CharField(max_length=60, blank=True, default="")
    notes = models.TextField(blank=True, default="")
    outcome = models.CharField(max_length=24, choices=HandoffOutcome.choices, blank=True, default="")
    fee_status = models.CharField(max_length=10, choices=FeeStatus.choices, default=FeeStatus.UNPRICED)
    dispute_reason = models.CharField(max_length=300, blank=True, default="")

    class Meta:
        constraints = [
            choice_check("fee_status", FeeStatus, "vendor_handoffs_fee_status_valid"),
            models.CheckConstraint(
                condition=models.Q(outcome="") | models.Q(outcome__in=HandoffOutcome.values),
                name="vendor_handoffs_outcome_valid",
            ),
        ]


class ServiceJobCost(models.Model):
    """A cost that is neither stock nor a vendor fee: outside-bought parts, courier (plan 3.8)."""

    job = models.ForeignKey(ServiceJob, on_delete=models.PROTECT, related_name="costs")
    description = models.CharField(max_length=200)
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    supplier_text = models.CharField(max_length=120, blank=True, default="")
    recorded_by = models.ForeignKey(USER, on_delete=models.PROTECT, related_name="+")
    recorded_at = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=models.Q(amount__gt=0), name="service_costs_positive")
        ]


class PaymentKind(models.TextChoices):
    DEPOSIT = "deposit"
    PART_PAYMENT = "part_payment"
    FINAL_PAYMENT = "final_payment"
    REFUND = "refund"


class ServicePayment(AppendOnlyModel):
    """Customer payment ledger, per job (plan 3.9). Append-only; a mistake is a reversing entry with a reason.

    `amount` is always positive; `kind` decides the direction. A reversal repeats the reversed entry's kind
    and method and points at it with `reversed_of`; it counts the opposite way."""

    job = models.ForeignKey(ServiceJob, on_delete=models.PROTECT, related_name="payments")
    kind = models.CharField(max_length=15, choices=PaymentKind.choices)
    method = models.ForeignKey("sales.PaymentMethod", on_delete=models.PROTECT, related_name="+")
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    reference = models.CharField(max_length=80, blank=True, default="")
    received_by = models.ForeignKey(USER, on_delete=models.PROTECT, related_name="+")
    received_at = models.DateTimeField(default=timezone.now)
    receipt_number = models.CharField(max_length=20, unique=True)  # SR-0001
    reversed_of = models.OneToOneField(
        "self", null=True, blank=True, on_delete=models.PROTECT, related_name="reversal"
    )
    reason = models.CharField(max_length=300, blank=True, default="")
    operation_id = models.UUIDField(null=True, blank=True, unique=True)  # idempotency
    # BSV1.5: the receipt as it was when the money moved (a frozen record, like a sales receipt); the PDF is
    # drawn from it alone, so it can be regenerated at any time and never changes afterwards.
    snapshot = models.JSONField(default=dict, blank=True)

    class Meta:
        constraints = [
            choice_check("kind", PaymentKind, "service_payments_kind_valid"),
            models.CheckConstraint(condition=models.Q(amount__gt=0), name="service_payments_positive"),
        ]


class VendorPayment(AppendOnlyModel):
    """Money paid to a vendor (plan 3.10); allocations map it to handoffs and must add up to the amount."""

    number = models.CharField(max_length=20, unique=True)  # VP-0001
    vendor = models.ForeignKey(Vendor, on_delete=models.PROTECT, related_name="payments")
    method = models.ForeignKey("sales.PaymentMethod", on_delete=models.PROTECT, related_name="+")
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    paid_at = models.DateTimeField(default=timezone.now)
    paid_by = models.ForeignKey(USER, on_delete=models.PROTECT, related_name="+")
    reference = models.CharField(max_length=80, blank=True, default="")
    note = models.CharField(max_length=300, blank=True, default="")
    reversed_of = models.OneToOneField(
        "self", null=True, blank=True, on_delete=models.PROTECT, related_name="reversal"
    )
    reason = models.CharField(max_length=300, blank=True, default="")
    operation_id = models.UUIDField(null=True, blank=True, unique=True)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=models.Q(amount__gt=0), name="vendor_payments_positive")
        ]


class VendorPaymentAllocation(AppendOnlyModel):
    payment = models.ForeignKey(VendorPayment, on_delete=models.PROTECT, related_name="allocations")
    handoff = models.ForeignKey(VendorHandoff, on_delete=models.PROTECT, related_name="allocations")
    amount = models.DecimalField(max_digits=12, decimal_places=2)

    class Meta:
        constraints = [models.CheckConstraint(condition=models.Q(amount__gt=0), name="vendor_alloc_positive")]


class ServiceInvoice(AppendOnlyModel):
    """A frozen invoice issued from the final charge (plan 3.11), SI-0001."""

    number = models.CharField(max_length=20, unique=True)
    job = models.ForeignKey(ServiceJob, on_delete=models.PROTECT, related_name="invoices")
    snapshot = models.JSONField()
    issued_at = models.DateTimeField(default=timezone.now)
    issued_by = models.ForeignKey(USER, on_delete=models.PROTECT, related_name="+")


class TimelineKind(models.TextChoices):
    CREATED = "created"
    STATUS = "status"
    PROVIDER = "provider"
    EDIT = "edit"
    NOTE = "note"
    QUOTE = "quote"  # BSV1.4: a quote revision was issued, approved, declined or superseded
    PART = "part"  # BSV1.6: a part was issued to the job or returned to stock
    PAYMENT = "payment"  # BSV1.5: money was taken, refunded or reversed


class ServiceTimelineEntry(AppendOnlyModel):
    """The job's timeline (plan 4): who did what and when. Append-only."""

    job = models.ForeignKey(ServiceJob, on_delete=models.PROTECT, related_name="timeline")
    kind = models.CharField(max_length=10, choices=TimelineKind.choices)
    from_status = models.CharField(max_length=20, blank=True, default="")
    to_status = models.CharField(max_length=20, blank=True, default="")
    reason = models.CharField(max_length=300, blank=True, default="")
    data = models.JSONField(default=dict, blank=True)
    actor = models.ForeignKey(USER, on_delete=models.PROTECT, related_name="+")
    actor_role = models.CharField(max_length=30, blank=True, default="")
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["created_at", "id"]
        constraints = [choice_check("kind", TimelineKind, "service_timeline_kind_valid")]

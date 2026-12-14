import uuid

from django.conf import settings
from django.db import models
from django.utils import timezone

from config.append_only import AppendOnlyModel
from config.dbutils import choice_check


class PaymentMethod(models.Model):
    """Configurable list (BE s6); seeded by post_migrate (config/reference_data.py)."""

    code = models.CharField(max_length=30, unique=True)
    name = models.CharField(max_length=60)
    is_active = models.BooleanField(default=True)


class SaleStatus(models.TextChoices):
    COMPLETED = "completed"
    CANCELLED = "cancelled"
    REFUNDED = "refunded"
    EXCHANGED = "exchanged"


class Sale(models.Model):
    """Never edited; only status moves to cancelled through the cancel service."""

    reference = models.CharField(max_length=20, unique=True)  # SAL-000001
    location = models.ForeignKey("branches.Location", on_delete=models.PROTECT, related_name="+")
    staff = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    status = models.CharField(max_length=20, choices=SaleStatus.choices, default=SaleStatus.COMPLETED)
    payment_method = models.ForeignKey(PaymentMethod, on_delete=models.PROTECT, related_name="+")
    total = models.DecimalField(max_digits=12, decimal_places=2)
    sold_at = models.DateTimeField(default=timezone.now)
    # B13.9 / B13.16: every new sale names its customer. Sales recorded before CR5 carry none (null): they
    # had no
    # customer fields to backfill from.
    customer = models.ForeignKey(
        "customers.Customer", null=True, blank=True, on_delete=models.PROTECT, related_name="sales"
    )
    # B15.5 (Ghana DPA 2012): the consent wording shown at this sale and when it was taken, kept with the sale
    # (the customer row keeps the first wording only). The wording is policy text, not personal data.
    consent_text = models.TextField(blank=True, default="")
    consent_at = models.DateTimeField(null=True, blank=True)
    operation_id = models.UUIDField(unique=True, default=uuid.uuid4)

    class Meta:
        constraints = [
            choice_check("status", SaleStatus, "sales_status_valid"),
            models.CheckConstraint(condition=models.Q(total__gte=0), name="sales_total_non_negative"),
        ]


class SaleLine(models.Model):
    sale = models.ForeignKey(Sale, on_delete=models.PROTECT, related_name="lines")
    item = models.ForeignKey("inventory.Item", on_delete=models.PROTECT, related_name="+")
    quantity = models.IntegerField()
    unit_price = models.DecimalField(max_digits=12, decimal_places=2)  # the ACTUAL price charged (B13.7)
    # B13.8: the range in force when the line was sold, kept so a later price change never rewrites the sale.
    max_price_snapshot = models.DecimalField(max_digits=12, decimal_places=2)  # the list price
    min_price_snapshot = models.DecimalField(max_digits=12, decimal_places=2)  # SA only in the API
    discount = models.DecimalField(max_digits=12, decimal_places=2)  # per unit: maximum minus actual price
    line_total = models.DecimalField(max_digits=12, decimal_places=2)
    # average_cost copied at sale time (OQ-16), 4 dp; SA and WA only, API shows 2 dp.
    unit_cost_snapshot = models.DecimalField(max_digits=14, decimal_places=4)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=models.Q(quantity__gt=0), name="sale_lines_qty_positive"),
            models.CheckConstraint(
                condition=models.Q(unit_price__gte=0), name="sale_lines_price_non_negative"
            ),
            models.CheckConstraint(
                condition=models.Q(unit_price__gte=models.F("min_price_snapshot"))
                & models.Q(unit_price__lte=models.F("max_price_snapshot")),
                name="sale_lines_price_within_snapshot",
            ),
            models.CheckConstraint(
                condition=models.Q(discount=models.F("max_price_snapshot") - models.F("unit_price")),
                name="sale_lines_discount_is_max_minus_actual",
            ),
            models.CheckConstraint(
                condition=models.Q(line_total__gte=0), name="sale_lines_total_non_negative"
            ),
            models.CheckConstraint(
                condition=models.Q(unit_cost_snapshot__gte=0), name="sale_lines_cost_non_negative"
            ),
        ]


class SaleCancellation(models.Model):
    sale = models.OneToOneField(Sale, on_delete=models.PROTECT, related_name="cancellation")
    reason = models.TextField()
    cancelled_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    cancelled_role = models.CharField(max_length=30)
    cancelled_at = models.DateTimeField(default=timezone.now)
    operation_id = models.UUIDField(unique=True, default=uuid.uuid4)


class ReceiptKind(models.TextChoices):
    RECEIPT = "receipt"
    CREDIT_NOTE = "credit_note"


class ReceiptCounter(models.Model):
    """One row per number series (B14.11). Locked with `select_for_update` while a number is issued, so
    numbers are sequential with no gaps and no duplicates under concurrency."""

    series = models.CharField(max_length=20, unique=True)  # "receipt", "credit_note"
    last_number = models.BigIntegerField(default=0)


class Receipt(AppendOnlyModel):
    """B14.11 (CR5b): an immutable receipt (or credit note, B14.14) with a frozen snapshot.

    Never updated or deleted: a database trigger refuses both. The snapshot holds what the customer may see
    and never the minimum, the cost or a discount against the range."""

    number = models.CharField(max_length=20, unique=True)  # RCP-000001 / CRN-000001
    sequence = models.BigIntegerField()
    kind = models.CharField(max_length=20, choices=ReceiptKind.choices, default=ReceiptKind.RECEIPT)
    sale = models.ForeignKey(Sale, on_delete=models.PROTECT, related_name="receipts")
    snapshot = models.JSONField()
    issued_at = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [
            choice_check("kind", ReceiptKind, "receipts_kind_valid"),
            models.UniqueConstraint(fields=["kind", "sequence"], name="receipts_unique_sequence_per_kind"),
            models.UniqueConstraint(fields=["sale", "kind"], name="receipts_one_per_sale_and_kind"),
        ]


class PublicMiss(models.Model):
    """Failed public-link lookups per client address and time window (B15.2, FIX-4). A shared, atomic counter
    in the database, so every worker and every restart counts the same misses."""

    key = models.CharField(max_length=64)  # the client address
    bucket = models.BigIntegerField()  # the window number: unix seconds // window length
    count = models.PositiveIntegerField(default=0)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["key", "bucket"], name="public_miss_unique_key_bucket")
        ]


class ShareChannel(models.TextChoices):
    LINK = "link"
    EMAIL = "email"


class EmailStatus(models.TextChoices):
    NONE = ""
    SENT = "sent"
    FAILED = "failed"
    NOT_CONFIGURED = "not_configured"


class ReceiptShare(models.Model):
    """B15.2 (CR5b): a secure link to one receipt. Only the SHA-256 of the 128-bit token is stored, so a
    copy of
    the database cannot open a receipt. The link stops working at `expires_at` or once revoked. Holds no
    e-mail address (the address is used once to send and never kept)."""

    receipt = models.ForeignKey(Receipt, on_delete=models.PROTECT, related_name="shares")
    token_hash = models.CharField(max_length=64, unique=True)
    channel = models.CharField(max_length=10, choices=ShareChannel.choices)
    email_status = models.CharField(max_length=20, choices=EmailStatus.choices, blank=True, default="")
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    created_at = models.DateTimeField(default=timezone.now)
    expires_at = models.DateTimeField()
    revoked_at = models.DateTimeField(null=True, blank=True)
    revoked_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    view_count = models.PositiveIntegerField(default=0)
    last_viewed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            choice_check("channel", ShareChannel, "receipt_shares_channel_valid"),
            choice_check("email_status", EmailStatus, "receipt_shares_email_status_valid"),
            models.CheckConstraint(
                condition=models.Q(expires_at__gt=models.F("created_at")),
                name="receipt_shares_expiry_after_create",
            ),
        ]

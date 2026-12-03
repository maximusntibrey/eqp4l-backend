import uuid

from django.conf import settings
from django.db import models
from django.db.models.functions import Length, Trim
from django.db.models.lookups import GreaterThan
from django.utils import timezone

from config.append_only import AppendOnlyModel
from config.dbutils import choice_check


class GoodsReceipt(models.Model):
    """A supplier receipt (GRN). Immutable once confirmed; corrections are adjustments (Sprint 4)."""

    reference = models.CharField(max_length=20, unique=True)  # GRN-000001
    location = models.ForeignKey("branches.Location", on_delete=models.PROTECT, related_name="+")
    supplier_name = models.CharField(max_length=200)  # matches the contract's maxLength
    notes = models.TextField(blank=True)
    received_at = models.DateTimeField(default=timezone.now)
    received_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    operation_id = models.UUIDField(unique=True, default=uuid.uuid4)


class GoodsReceiptLine(models.Model):
    receipt = models.ForeignKey(GoodsReceipt, on_delete=models.PROTECT, related_name="lines")
    item = models.ForeignKey("inventory.Item", on_delete=models.PROTECT, related_name="+")
    quantity = models.IntegerField()
    unit_cost = models.DecimalField(max_digits=12, decimal_places=2)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=models.Q(quantity__gt=0), name="receipt_lines_qty_positive"),
            models.CheckConstraint(
                condition=models.Q(unit_cost__gte=0), name="receipt_lines_cost_non_negative"
            ),
        ]


class AdjustmentReason(models.TextChoices):
    DAMAGE = "damage"
    LOSS = "loss"
    FOUND = "found"
    COUNT_CORRECTION = "count_correction"


class StockAdjustment(AppendOnlyModel):
    """One warehouse stock adjustment (B13.11, CR7): damage, loss, found or a count correction, with a reason.

    Append-only like the ledger it posts to: a mistake is corrected by a new adjustment, never an edit.
    """

    reference = models.CharField(max_length=20, unique=True)  # ADJ-000001
    location = models.ForeignKey("branches.Location", on_delete=models.PROTECT, related_name="+")
    reason_type = models.CharField(max_length=20, choices=AdjustmentReason.choices)
    reason = models.TextField()
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    created_role = models.CharField(max_length=30)
    created_at = models.DateTimeField(default=timezone.now)
    operation_id = models.UUIDField(unique=True, default=uuid.uuid4)

    class Meta:
        constraints = [
            choice_check("reason_type", AdjustmentReason, "adjustments_reason_valid"),
            models.CheckConstraint(
                condition=GreaterThan(Length(Trim("reason")), 0), name="adjustments_reason_not_blank"
            ),
        ]


class StockAdjustmentLine(AppendOnlyModel):
    adjustment = models.ForeignKey(StockAdjustment, on_delete=models.PROTECT, related_name="lines")
    item = models.ForeignKey("inventory.Item", on_delete=models.PROTECT, related_name="+")
    quantity_delta = models.IntegerField()  # signed change of on hand
    counted_quantity = models.IntegerField(null=True, blank=True)  # only for a count correction
    on_hand_after = models.IntegerField()

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["adjustment", "item"], name="adjustment_lines_item_once"),
            models.CheckConstraint(
                condition=~models.Q(quantity_delta=0), name="adjustment_lines_delta_not_zero"
            ),
            models.CheckConstraint(
                condition=models.Q(on_hand_after__gte=0), name="adjustment_lines_after_non_negative"
            ),
        ]

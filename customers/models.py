"""Customers (B13.16, CR5c): one row per person, identified by the normalised phone number.

The phone number is the identity: the same number is always the same customer (never duplicated, enforced by a
database unique constraint on the canonical form) and the same name with a different number is a different
customer. There is no delete. Name and email may be edited by Super Admin and Warehouse Admin only
(`customers.edit`), and every edit is audited without the personal details in before/after.
"""

from django.conf import settings
from django.db import models
from django.db.models.functions import Length, Trim
from django.db.models.lookups import GreaterThan
from django.utils import timezone


class Customer(models.Model):
    phone = models.CharField(max_length=20, unique=True)  # canonical form, e.g. +233241234567
    name = models.CharField(max_length=200)
    email = models.EmailField(blank=True)
    consent_text = models.TextField(blank=True)  # the wording the customer agreed to, when one was shown
    consent_at = models.DateTimeField(null=True, blank=True)
    # B15.5: set when the personal details were erased (retention or a request); the row stays so sales keep
    # their link, but name, phone, email and consent are gone.
    erased_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    updated_at = models.DateTimeField(auto_now=True)
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(phone__regex=r"^\+[1-9][0-9]{7,14}$"), name="customers_phone_canonical"
            ),
            models.CheckConstraint(
                condition=GreaterThan(Length(Trim("name")), 0), name="customers_name_not_blank"
            ),
        ]

    def __str__(self) -> str:
        return self.reference

    @property
    def reference(self) -> str:
        return f"CUS-{self.pk:06d}"

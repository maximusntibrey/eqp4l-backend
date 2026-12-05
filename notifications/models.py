"""The single notification system (B12.10, D14): one row per recipient, read state on the row.

A notification is addressed to one user, or to a role (with a location scope for the location-bound roles).
`notify()` resolves a role address into one row per active holder at the moment it is sent, so every
read is a plain "my rows" query and nobody can see another user's row. A notification never grants a
permission and carries no cost, customer detail or minimum price (see `notifications.services`).
"""

from django.conf import settings
from django.db import models
from django.utils import timezone


class Notification(models.Model):
    recipient = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="notifications"
    )
    audience_role = models.CharField(max_length=30, blank=True)  # set when addressed to a role
    scope_location = models.ForeignKey(
        "branches.Location", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    type = models.CharField(max_length=60)  # open-ended, like audit actions (e.g. assignment_created)
    payload = models.JSONField(default=dict, blank=True)
    # Same dedupe key to the same recipient is stored once: a retried action never notifies twice.
    dedupe_key = models.CharField(max_length=120, blank=True)
    created_at = models.DateTimeField(default=timezone.now)
    read_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["recipient", "dedupe_key"],
                condition=~models.Q(dedupe_key=""),
                name="notifications_unique_dedupe_per_recipient",
            ),
        ]
        indexes = [models.Index(fields=["recipient", "read_at", "-created_at"], name="notif_inbox_idx")]
        ordering = ["-created_at", "-id"]

    def __str__(self) -> str:
        return f"{self.type} -> {self.recipient_id}"

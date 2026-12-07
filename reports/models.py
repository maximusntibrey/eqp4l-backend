"""Stored report history (B15.3, O3.11, O3.12).

`GeneratedReport` is append-only: a generated file is never changed or removed by the application (database
trigger and role grants, like the ledger). Its bytes are kept in the database, so they are private (no static
route), included in every database backup and covered by the same retention decision as the backups. The
SHA-256 is checked on every download. `ReportRunLog` records every scheduled attempt, including failures.
"""

from django.db import models
from django.db.models import Q
from django.utils import timezone

from config.append_only import AppendOnlyModel
from config.dbutils import choice_check


class ReportPeriod(models.TextChoices):
    DAILY = "daily"
    WEEKLY = "weekly"
    MONTHLY = "monthly"


class FileFormat(models.TextChoices):
    PDF = "pdf"
    CSV = "csv"
    XLSX = "xlsx"


class RunStatus(models.TextChoices):
    OK = "ok"
    FAILED = "failed"


class GeneratedReport(AppendOnlyModel):
    kind = models.CharField(max_length=20, default="sales")
    period = models.CharField(max_length=10, choices=ReportPeriod.choices)
    period_key = models.CharField(max_length=12)  # 2026-12-04, 2026-W49, 2026-11 (Africa/Accra)
    date_from = models.DateField()
    date_to = models.DateField()
    location = models.ForeignKey(
        "branches.Location", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )  # null: every branch (Super Admin only)
    file_format = models.CharField(max_length=5, choices=FileFormat.choices)
    content = models.BinaryField()
    size = models.PositiveIntegerField()
    sha256 = models.CharField(max_length=64)
    generated_at = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [
            choice_check("period", ReportPeriod, "generated_reports_period_valid"),
            choice_check("file_format", FileFormat, "generated_reports_format_valid"),
            models.UniqueConstraint(
                fields=["kind", "period", "period_key", "location", "file_format"],
                condition=Q(location__isnull=False),
                name="generated_reports_unique_per_branch",
            ),
            models.UniqueConstraint(
                fields=["kind", "period", "period_key", "file_format"],
                condition=Q(location__isnull=True),
                name="generated_reports_unique_all_branches",
            ),
        ]
        indexes = [models.Index(fields=["kind", "period", "-date_from"], name="generated_reports_list_idx")]


class ReportRunLog(models.Model):
    """One row per scheduled attempt. The error text is the exception class only (never data)."""

    kind = models.CharField(max_length=20, default="sales")
    period = models.CharField(max_length=10)
    period_key = models.CharField(max_length=12)
    location = models.ForeignKey(
        "branches.Location", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    status = models.CharField(max_length=10, choices=RunStatus.choices)
    error = models.CharField(max_length=200, blank=True)
    started_at = models.DateTimeField(default=timezone.now)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [choice_check("status", RunStatus, "report_run_log_status_valid")]
        ordering = ["-id"]

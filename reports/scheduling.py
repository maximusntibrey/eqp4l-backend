"""Scheduled sales reports (B15.3, O3.11): daily, weekly and monthly, in whole Africa/Accra days.

`run_due` is safe to run as often as the scheduler likes: for every completed period inside the catch-up
window and every target (each active branch, and all branches) it makes the three files once. A repeat finds
them present and does nothing (and the unique constraints make a concurrent run lose cleanly). A run that
fails is logged, alerts the Super Admins through the notification system and is retried by the next run.
"""

import logging
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from django.db import IntegrityError, connection, transaction
from django.utils import timezone

from audit.services import record_event
from branches.models import Location, LocationKind
from notifications.services import notify_safe
from reports import render
from reports.files import sha256
from reports.models import FileFormat, GeneratedReport, ReportPeriod, ReportRunLog, RunStatus
from reports.periods import ACCRA
from reports.sales_report import build_sales_report
from roles import constants as c

log = logging.getLogger(__name__)
LOOKBACK = {ReportPeriod.DAILY: 7, ReportPeriod.WEEKLY: 4, ReportPeriod.MONTHLY: 3}  # missed-run catch-up
RENDERERS = {
    FileFormat.PDF: render.report_pdf,
    FileFormat.CSV: render.report_csv,
    FileFormat.XLSX: render.report_xlsx,
}
LOCK_ID = 15_003_001  # advisory lock: two scheduler runs never overlap


@dataclass(frozen=True)
class Period:
    period: str
    key: str
    date_from: date
    date_to: date


def due_periods(now: datetime) -> list[Period]:
    """Completed periods (every day of them is before today in Accra), newest first within each kind."""
    today = now.astimezone(ACCRA).date()
    out: list[Period] = []
    for i in range(1, LOOKBACK[ReportPeriod.DAILY] + 1):
        day = today - timedelta(days=i)
        out.append(Period(ReportPeriod.DAILY, day.isoformat(), day, day))
    monday = today - timedelta(days=today.weekday())
    for i in range(1, LOOKBACK[ReportPeriod.WEEKLY] + 1):
        start = monday - timedelta(weeks=i)
        iso = start.isocalendar()
        out.append(
            Period(ReportPeriod.WEEKLY, f"{iso.year}-W{iso.week:02d}", start, start + timedelta(days=6))
        )
    first = today.replace(day=1)
    for _ in range(LOOKBACK[ReportPeriod.MONTHLY]):
        last_day = first - timedelta(days=1)
        first = last_day.replace(day=1)
        out.append(Period(ReportPeriod.MONTHLY, first.strftime("%Y-%m"), first, last_day))
    return out


def _existing(period: Period, location: Location | None) -> int:
    return GeneratedReport.objects.filter(
        kind="sales", period=period.period, period_key=period.key, location=location
    ).count()


def generate(period: Period, location: Location | None) -> bool:
    """Make the three files for one period and target. False when they already exist."""
    if _existing(period, location) == len(FileFormat):
        return False
    report = build_sales_report(
        date_from=period.date_from,
        date_to=period.date_to,
        location_id=location.pk if location else None,
        scope_label=location.name if location else "All branches",
    )
    files = {fmt: RENDERERS[fmt](report) for fmt in FileFormat}
    try:
        with transaction.atomic():
            for fmt, content in files.items():
                GeneratedReport.objects.create(
                    period=period.period,
                    period_key=period.key,
                    date_from=period.date_from,
                    date_to=period.date_to,
                    location=location,
                    file_format=fmt,
                    content=content,
                    size=len(content),
                    sha256=sha256(content),
                )
            record_event(
                "report_generated",
                actor=None,
                actor_login_id="system",
                location=location,
                target_type="report",
                target_ref="sales",
                after={
                    "report": "sales",
                    "format": "scheduled",
                    "period": period.period,
                    "period_key": period.key,
                    "rows": {t.key: len(t.rows) for t in report.tables},
                    "sha256": {fmt: sha256(content) for fmt, content in files.items()},
                },
            )
    except IntegrityError:  # another run stored them first: nothing to do
        return False
    return True


def _failure_logged_today(period: Period, location: Location | None, now: datetime) -> bool:
    """One failure row per target and period per Africa/Accra day (retries all day add none)."""
    local = now.astimezone(ACCRA)
    start = local.replace(hour=0, minute=0, second=0, microsecond=0)
    return ReportRunLog.objects.filter(
        status=RunStatus.FAILED,
        period=period.period,
        period_key=period.key,
        location=location,
        started_at__gte=start,
    ).exists()


def run_due(now: datetime | None = None) -> dict[str, int]:
    """Generate every missing scheduled report. Returns counts: created, skipped, failed.

    The whole run is one transaction holding `pg_try_advisory_xact_lock`: the database releases the lock at
    commit or rollback, so a pooled connection can never keep it, and a second run at the same time returns
    `skipped: -1` and does nothing. Each target runs in its own savepoint."""
    now = now or timezone.now()
    counts = {"created": 0, "skipped": 0, "failed": 0}
    with transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_try_advisory_xact_lock(%s)", [LOCK_ID])
            if not cursor.fetchone()[0]:
                counts["skipped"] = -1  # another run holds the lock
                return counts
        targets: list[Location | None] = [
            None,
            *Location.objects.filter(kind=LocationKind.BRANCH, is_active=True),
        ]
        for period in due_periods(now):
            for location in targets:
                started = timezone.now()
                try:
                    with transaction.atomic():
                        made = generate(period, location)
                except Exception as error:
                    log.exception("scheduled report %s %s failed", period.period, period.key)
                    if not _failure_logged_today(period, location, started):
                        ReportRunLog.objects.create(
                            period=period.period,
                            period_key=period.key,
                            location=location,
                            status=RunStatus.FAILED,
                            error=type(error).__name__,
                            started_at=started,
                            finished_at=timezone.now(),
                        )
                    notify_safe(
                        "report_failed",
                        role=c.SUPER_ADMIN,
                        payload={"report": "sales", "period": period.period, "period_key": period.key},
                        dedupe_key=(
                            f"report-failed-{period.period}-{period.key}-{location.pk if location else 0}-"
                            f"{now.astimezone(ACCRA).date().isoformat()}"
                        ),
                    )
                    counts["failed"] += 1
                    continue
                if made:
                    ReportRunLog.objects.create(
                        period=period.period,
                        period_key=period.key,
                        location=location,
                        status=RunStatus.OK,
                        started_at=started,
                        finished_at=timezone.now(),
                    )
                    counts["created"] += 1
                else:
                    counts["skipped"] += 1
    return counts


def checksum_ok(row: GeneratedReport) -> bool:
    return sha256(bytes(row.content)) == row.sha256

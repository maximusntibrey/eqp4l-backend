# mypy: disable-error-code="index, union-attr, arg-type"
"""B15.3 (CR5c): scheduled daily, weekly and monthly sales reports kept as immutable, downloadable history."""

import hashlib
import io
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import pytest
from django.core.management import call_command
from django.db import DatabaseError, connection, connections, transaction

from audit.models import AuditEvent
from config.append_only import AppendOnlyError
from inventory.models import Item, ItemPrice
from notifications.models import Notification
from reports import scheduling
from reports.models import GeneratedReport, ReportRunLog
from reports.scheduling import due_periods, run_due
from sales.models import Sale
from tests import factories
from tests.api import client_as
from tests.test_b6_sales import stock
from tests.test_b14_price_audit import at_branch, sell

NOW = datetime(2026, 12, 7, 10, 0, tzinfo=UTC)  # a Monday
LIST = "/api/v1/report-history/"


@pytest.fixture
def item(locations: dict[str, Any]) -> Item:
    row = Item.objects.create(
        sku="SKU-H", name="History item", category=factories.category("Laptop"), status="active"
    )
    ItemPrice.objects.create(item=row, min_price=Decimal("80.00"), max_price=Decimal("100.00"))
    stock(locations["a"], row, 20)
    stock(locations["b"], row, 20)
    return row


@pytest.fixture
def two_branch_sales(users: dict[str, Any], locations: dict[str, Any], item: Item) -> None:
    """One sale at A (90.00) and one at B (95.00), both on Friday 2026-12-04."""
    a = at_branch(users, "ba", locations["a"])
    b = at_branch(users, "sa", locations["b"])
    sa_a = sell(a, item, "90.00").json()
    sa_b = sell(b, item, "95.00").json()
    when = datetime(2026, 12, 4, 12, 0, tzinfo=UTC)
    Sale.objects.filter(pk__in=[sa_a["id"], sa_b["id"]]).update(sold_at=when)


def test_due_periods_are_the_completed_days_weeks_and_months_in_accra() -> None:
    periods = {(p.period, p.key): p for p in due_periods(NOW)}
    assert ("daily", "2026-12-06") in periods and (
        "daily",
        "2026-12-07",
    ) not in periods  # today is not complete
    assert len([k for k in periods if k[0] == "daily"]) == 7
    week = periods[("weekly", "2026-W49")]
    assert (week.date_from.isoformat(), week.date_to.isoformat()) == ("2026-11-30", "2026-12-06")
    assert ("weekly", "2026-W50") not in periods  # this week is still running
    month = periods[("monthly", "2026-11")]
    assert (month.date_from.isoformat(), month.date_to.isoformat()) == ("2026-11-01", "2026-11-30")
    assert ("monthly", "2026-12") not in periods
    assert ("monthly", "2026-08") not in periods and ("monthly", "2026-09") in periods


def test_year_boundaries_use_the_iso_week_year_and_previous_month() -> None:
    periods = {(p.period, p.key): p for p in due_periods(datetime(2027, 1, 4, 9, 0, tzinfo=UTC))}
    assert ("weekly", "2026-W53") in periods and ("monthly", "2026-12") in periods
    assert periods[("monthly", "2026-12")].date_to.isoformat() == "2026-12-31"


@pytest.mark.django_db
def test_a_run_creates_three_files_per_period_and_target_once(locations: dict[str, Any]) -> None:
    first = run_due(NOW)
    periods = len(due_periods(NOW))
    targets = 3  # all branches, A, B (the warehouse has no sales)
    assert first == {"created": periods * targets, "skipped": 0, "failed": 0}
    assert GeneratedReport.objects.count() == periods * targets * 3
    again = run_due(NOW)
    assert again == {"created": 0, "skipped": periods * targets, "failed": 0}  # idempotent
    assert GeneratedReport.objects.count() == periods * targets * 3
    assert ReportRunLog.objects.filter(status="ok").count() == periods * targets


def test_the_files_hold_the_scoped_figures_and_a_matching_checksum(
    two_branch_sales: None, locations: dict[str, Any]
) -> None:
    run_due(NOW)
    day = {"period": "daily", "period_key": "2026-12-04", "file_format": "csv"}
    mine = GeneratedReport.objects.get(location=locations["a"], **day)
    other = GeneratedReport.objects.get(location=locations["b"], **day)
    everything = GeneratedReport.objects.get(location=None, **day)
    text = lambda r: bytes(r.content).decode("utf-8-sig")  # noqa: E731
    assert "90.00" in text(mine) and "95.00" not in text(mine)
    assert "95.00" in text(other) and "90.00" not in text(other)
    assert "90.00" in text(everything) and "95.00" in text(everything) and "185.00" in text(everything)
    for row in (mine, other, everything):
        assert row.sha256 == hashlib.sha256(bytes(row.content)).hexdigest() and row.size == len(row.content)
    week = GeneratedReport.objects.get(
        location=None, period="weekly", period_key="2026-W49", file_format="csv"
    )
    assert "185.00" in text(week)  # the weekly report includes Friday's sales
    pdf = GeneratedReport.objects.get(
        location=None, file_format="pdf", **{k: v for k, v in day.items() if k != "file_format"}
    )
    assert bytes(pdf.content).startswith(b"%PDF-")
    xlsx = GeneratedReport.objects.get(
        location=None, file_format="xlsx", **{k: v for k, v in day.items() if k != "file_format"}
    )
    assert bytes(xlsx.content)[:2] == b"PK"


def test_each_scheduled_generation_is_audited_without_the_file(two_branch_sales: None) -> None:
    run_due(NOW)
    events = AuditEvent.objects.filter(action="report_generated", actor_login_id="system")
    assert events.count() == len(due_periods(NOW)) * 3
    one = events.first()
    assert (
        one is not None
        and one.after_values["format"] == "scheduled"
        and set(one.after_values["sha256"]) == {"pdf", "csv", "xlsx"}
    )


def test_a_failure_is_logged_alerted_leaves_no_partial_files_and_is_retried(
    users: dict[str, Any], locations: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    real = scheduling.build_sales_report

    def broken(**kwargs: Any) -> Any:
        if kwargs["location_id"] == locations["b"].pk:
            raise RuntimeError("boom with secret detail")
        return real(**kwargs)

    monkeypatch.setattr(scheduling, "build_sales_report", broken)
    counts = run_due(NOW)
    periods = len(due_periods(NOW))
    assert counts["failed"] == periods and counts["created"] == periods * 2
    assert not GeneratedReport.objects.filter(location=locations["b"]).exists()
    failure = ReportRunLog.objects.filter(status="failed").first()
    assert failure is not None and failure.error == "RuntimeError" and "secret" not in failure.error
    alerts = Notification.objects.filter(type="report_failed", recipient=users["sa"])
    assert alerts.count() == periods and "secret" not in str(alerts.first().payload)
    run_due(NOW)  # still failing: the same alert is not repeated the same day
    assert Notification.objects.filter(type="report_failed", recipient=users["sa"]).count() == periods
    monkeypatch.setattr(scheduling, "build_sales_report", real)
    assert run_due(NOW)["created"] == periods  # the next run retries only what is missing


def test_stored_files_are_immutable(two_branch_sales: None) -> None:
    run_due(NOW)
    row = GeneratedReport.objects.first()
    assert row is not None
    row.size = 1
    with pytest.raises(AppendOnlyError):
        row.save()
    with pytest.raises(AppendOnlyError):
        row.delete()
    with pytest.raises(AppendOnlyError):
        GeneratedReport.objects.filter(pk=row.pk).update(size=1)
    for sql in (
        "UPDATE reports_generatedreport SET size = 1",
        "DELETE FROM reports_generatedreport",
        "TRUNCATE reports_generatedreport",
    ):
        with pytest.raises(DatabaseError), transaction.atomic(), connection.cursor() as cur:
            cur.execute(sql)


def test_two_runs_never_overlap(locations: dict[str, Any]) -> None:
    other = connections["default"].copy()
    with other.cursor() as cur:
        cur.execute("SELECT pg_advisory_lock(%s)", [scheduling.LOCK_ID])
    try:
        assert run_due(NOW)["skipped"] == -1 and not GeneratedReport.objects.exists()
    finally:
        with other.cursor() as cur:
            cur.execute("SELECT pg_advisory_unlock(%s)", [scheduling.LOCK_ID])
        other.close()
    assert run_due(NOW)["created"] > 0


def test_the_command_runs_reports_catches_up_and_validates_now(locations: dict[str, Any]) -> None:
    out = io.StringIO()
    call_command("run_scheduled_reports", "--now", "2026-12-07T10:00:00+00:00", stdout=out)
    assert f"created {len(due_periods(NOW)) * 3}" in out.getvalue()
    out = io.StringIO()
    call_command(
        "run_scheduled_reports", "--now", "2026-12-07T10:00:00", stdout=out
    )  # naive time is accepted
    assert "created 0" in out.getvalue()
    out = io.StringIO()
    call_command(
        "run_scheduled_reports", "--now", "2026-12-09T10:00:00+00:00", stdout=out
    )  # two days later: catch-up
    assert "created 6" in out.getvalue()  # two new daily reports (the 7th and 8th), 3 targets each
    with pytest.raises(Exception, match="ISO"):
        call_command("run_scheduled_reports", "--now", "yesterday")


# ---- API ---------------------------------------------------------------------------------------------------


def test_the_list_is_scoped_by_role(
    two_branch_sales: None, users: dict[str, Any], locations: dict[str, Any], make_user: Any
) -> None:
    run_due(NOW)
    sa = client_as(users["sa"])
    ba_a = at_branch(users, "ba", locations["a"])
    everything = sa.get(LIST, {"page_size": 100}).json()
    mine = ba_a.get(LIST, {"page_size": 100}).json()
    assert everything["count"] == len(due_periods(NOW)) * 3 * 3 and mine["count"] == len(due_periods(NOW)) * 3
    assert {r["branch"]["code"] for r in mine["results"]} == {"A"}  # never the all-branches files or B
    assert any(r["branch"] is None for r in everything["results"])
    keys = set(everything["results"][0])
    assert keys == {
        "id",
        "kind",
        "period",
        "period_key",
        "date_from",
        "date_to",
        "branch",
        "file_format",
        "size",
        "sha256",
        "generated_at",
    }
    assert ba_a.get(LIST, {"branch": locations["b"].pk}).status_code == 403
    assert (
        sa.get(LIST, {"branch": locations["b"].pk, "period": "weekly", "file_format": "pdf"}).json()["count"]
        == 4
    )


def test_list_filters_and_bad_input(users: dict[str, Any], locations: dict[str, Any]) -> None:
    run_due(NOW)
    sa = client_as(users["sa"])
    weekly = sa.get(LIST, {"period": "weekly", "page_size": 100}).json()
    assert {r["period"] for r in weekly["results"]} == {"weekly"}
    bad = sa.get(LIST, {"period": "yearly"})
    assert bad.status_code == 400 and bad.json()["errors"][0]["field"] == "period"
    assert sa.get(LIST, {"page_size": 1000}).json()["page_size"] == 100


@pytest.mark.parametrize("who", ["wa", "cw"])
def test_warehouse_roles_are_refused(who: str, users: dict[str, Any]) -> None:
    client = client_as(users[who])
    assert client.get(LIST).status_code == 403 and client.get(LIST + "1/download/").status_code == 403


def test_front_staff_and_anonymous_are_refused(users: dict[str, Any], locations: dict[str, Any]) -> None:
    from rest_framework.test import APIClient

    assert at_branch(users, "fs", locations["a"]).get(LIST).status_code == 403
    assert APIClient().get(LIST).status_code in (401, 403)


def test_download_returns_the_exact_stored_bytes_and_is_audited(
    two_branch_sales: None, users: dict[str, Any], locations: dict[str, Any]
) -> None:
    run_due(NOW)
    row = GeneratedReport.objects.get(
        location=locations["a"], period="daily", period_key="2026-12-04", file_format="pdf"
    )
    ba = at_branch(users, "ba", locations["a"])
    response = ba.get(f"{LIST}{row.pk}/download/")
    assert response.status_code == 200 and response["Content-Type"] == "application/pdf"
    assert response.content == bytes(row.content) and "no-store" in response["Cache-Control"]
    assert response["Content-Disposition"] == 'attachment; filename="sales-daily-2026-12-04-A.pdf"'
    event = AuditEvent.objects.get(action="report_downloaded")
    assert (
        event.actor_id == users["ba"].pk
        and event.after_values["sha256"] == row.sha256
        and event.location_id == locations["a"].pk
    )
    everything = GeneratedReport.objects.get(
        location=None, period="daily", period_key="2026-12-04", file_format="csv"
    )
    sa = client_as(users["sa"]).get(f"{LIST}{everything.pk}/download/")
    assert sa.status_code == 200 and sa["Content-Disposition"].endswith('-all.csv"')


def test_another_branchs_or_the_all_branches_file_is_a_404_for_a_branch_admin(
    users: dict[str, Any], locations: dict[str, Any]
) -> None:
    run_due(NOW)
    ba = at_branch(users, "ba", locations["a"])
    foreign = GeneratedReport.objects.filter(location=locations["b"]).first()
    everything = GeneratedReport.objects.filter(location=None).first()
    assert foreign is not None and everything is not None
    for row in (foreign, everything):
        response = ba.get(f"{LIST}{row.pk}/download/")
        assert response.status_code == 404 and response.json()["code"] == "not_found"
    assert ba.get(f"{LIST}999999/download/").status_code == 404
    assert not AuditEvent.objects.filter(action="report_downloaded").exists()


def test_a_corrupted_file_is_refused_and_alerted(
    users: dict[str, Any], locations: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    run_due(NOW)
    row = GeneratedReport.objects.filter(location=None).first()
    assert row is not None
    monkeypatch.setattr("reports.history_views.checksum_ok", lambda r: False)
    response = client_as(users["sa"]).get(f"{LIST}{row.pk}/download/")
    assert response.status_code == 500 and response.json()["code"] == "integrity_error"
    assert Notification.objects.filter(type="report_failed", recipient=users["sa"]).exists()
    assert not AuditEvent.objects.filter(action="report_downloaded").exists()


def test_the_history_never_holds_cost_or_a_minimum(two_branch_sales: None) -> None:
    run_due(NOW)
    for row in GeneratedReport.objects.filter(file_format="csv"):
        text = bytes(row.content).decode("utf-8-sig").lower()
        assert "80.00" not in text and "cost" not in text and "min_price" not in text

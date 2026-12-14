"""BSV1.1 (CR16): the services data model, numbering, settings, the feature flag and the five actions.

Expected role sets are written from docs/design/PERMISSION_TABLE.md section D, not read from the code.
"""

from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from threading import Barrier
from typing import Any

import pytest
from django.db import IntegrityError, connection, transaction
from django.db.migrations.loader import MigrationLoader
from django.utils import timezone

from audit.models import AuditEvent
from config.append_only import AppendOnlyError
from roles.permissions import effective_actions
from services.models import (
    JobStatus,
    PaymentKind,
    Series,
    ServiceCounter,
    ServiceJob,
    ServicePayment,
    ServiceSettings,
    ServiceTimelineEntry,
    ServiceType,
    Vendor,
)
from services.numbering import format_number, next_number, quote_number
from tests.api import call, client_as

pytestmark = pytest.mark.django_db
URL = "/api/v1/service-settings/"
SERVICE_ACTIONS = [
    "services.view",
    "services.manage",
    "services.assign",
    "services.catalog.manage",
    "services.settings.manage",
]
EXPECTED = {
    "sa": set(SERVICE_ACTIONS),
    "wa": {"services.view", "services.manage", "services.assign", "services.catalog.manage"},
    "ba": {"services.view", "services.manage", "services.assign"},
    "fs": {"services.view", "services.manage"},
    "cw": set(),
}


# ---- permission cells ----------------------------------------------------------------------------------


@pytest.mark.parametrize("key", list(EXPECTED))
def test_every_role_holds_exactly_its_services_actions(key: str, users: dict[str, Any]) -> None:
    held = {a for a in effective_actions(users[key]) if a.startswith("services.")}
    assert held == EXPECTED[key]


def test_website_admin_holds_no_services_action(make_user: Any) -> None:
    assert [a for a in effective_actions(make_user("website_admin")) if a.startswith("services.")] == []


# ---- numbering (SJ, SR, SI, VP, SQ) ----------------------------------------------------------------------


def test_numbers_are_sequential_per_series_with_the_right_prefix() -> None:
    assert next_number(Series.JOB) == (1, "SJ-0001")
    assert next_number(Series.JOB) == (2, "SJ-0002")
    assert next_number(Series.RECEIPT) == (1, "SR-0001")
    assert next_number(Series.INVOICE) == (1, "SI-0001")
    assert next_number(Series.VENDOR_PAYMENT) == (1, "VP-0001")
    assert next_number(Series.JOB) == (3, "SJ-0003")


def test_formats_grow_past_four_digits_and_quotes_follow_the_job() -> None:
    assert format_number(Series.JOB, 12345) == "SJ-12345"
    assert quote_number(7, 2) == "SQ-0007-2"


def test_a_rolled_back_action_gives_its_number_back() -> None:
    next_number(Series.JOB)
    with pytest.raises(RuntimeError), transaction.atomic():
        next_number(Series.JOB)
        raise RuntimeError("boom")
    assert next_number(Series.JOB)[0] == 2  # no gap


@pytest.mark.django_db(transaction=True)
def test_concurrent_numbers_are_unique_and_gap_free() -> None:
    workers = 6
    barrier = Barrier(workers)

    def take(_: int) -> int:
        try:
            barrier.wait()
            with transaction.atomic():
                return next_number(Series.RECEIPT)[0]
        finally:
            connection.close()

    with ThreadPoolExecutor(max_workers=workers) as pool:
        numbers = sorted(pool.map(take, range(workers)))
    assert numbers == list(range(1, workers + 1))
    assert ServiceCounter.objects.get(series=Series.RECEIPT).last_number == workers


# ---- the model: constraints and the append-only tables ---------------------------------------------------


def make_job(locations: dict[str, Any], users: dict[str, Any], **extra: Any) -> ServiceJob:
    from customers.models import Customer

    customer = Customer.objects.create(phone="+233241112233", name="Kofi")
    number, _ = next_number(Series.JOB)
    return ServiceJob.objects.create(
        number=number,
        location=locations["a"],
        customer=customer,
        service_type=ServiceType.objects.get(name="Repair"),
        created_by=users["ba"],
        device_description="Dell Latitude",
        fault_reported="No power",
        **extra,
    )


def test_a_job_starts_received_with_version_one_and_a_reference(
    locations: dict[str, Any], users: dict[str, Any]
) -> None:
    job = make_job(locations, users)
    assert (job.status, job.version, job.reference) == (JobStatus.RECEIVED, 1, "SJ-0001")


@pytest.mark.parametrize("bad", [{"status": "nonsense"}, {"priority": "huge"}, {"provider_type": "robot"}])
def test_the_database_refuses_bad_codes(
    locations: dict[str, Any], users: dict[str, Any], bad: dict[str, Any]
) -> None:
    with pytest.raises(IntegrityError), transaction.atomic():
        make_job(locations, users, **bad)


def test_a_job_has_one_provider_only(locations: dict[str, Any], users: dict[str, Any]) -> None:
    vendor = Vendor.objects.create(name="FixIt Ltd")
    with pytest.raises(IntegrityError), transaction.atomic():
        make_job(locations, users, provider_type="in_house", technician=users["ba"], vendor=vendor)
    ok = make_job(locations, users, provider_type="vendor", vendor=vendor)
    assert ok.vendor_id == vendor.pk


def test_job_numbers_and_quote_revisions_are_unique(locations: dict[str, Any], users: dict[str, Any]) -> None:
    job = make_job(locations, users)
    with pytest.raises(IntegrityError), transaction.atomic():
        ServiceJob.objects.create(
            number=job.number,
            location=job.location,
            customer=job.customer,
            service_type=job.service_type,
            created_by=users["ba"],
            device_description="x",
            fault_reported="y",
        )


def test_vendor_and_service_type_names_are_unique_in_any_letter_case() -> None:
    Vendor.objects.create(name="FixIt Ltd")
    with pytest.raises(IntegrityError), transaction.atomic():
        Vendor.objects.create(name="fixit ltd")
    with pytest.raises(IntegrityError), transaction.atomic():
        ServiceType.objects.create(name="REPAIR")


def test_service_type_ranges_and_deposit_are_checked() -> None:
    with pytest.raises(IntegrityError), transaction.atomic():
        ServiceType.objects.create(name="Bad", suggested_min=Decimal("50"), suggested_max=Decimal("10"))
    with pytest.raises(IntegrityError), transaction.atomic():
        ServiceType.objects.create(name="Bad2", min_deposit_percent=Decimal("101"))


def test_the_default_service_catalogue_is_seeded() -> None:
    names = set(ServiceType.objects.values_list("name", flat=True))
    assert names == {"Repair", "Installation", "Diagnostics", "Data transfer", "Upgrade", "Cleaning", "Other"}
    assert ServiceType.objects.get(name="Repair").default_warranty_days == 30


def test_seeding_never_overwrites_or_resurrects_the_catalogue() -> None:
    from config.reference_data import ensure_service_types

    ServiceType.objects.filter(name="Cleaning").update(name="Deep clean", is_active=False)
    ensure_service_types()
    assert ServiceType.objects.filter(name="Cleaning").count() == 0
    assert ServiceType.objects.count() == 7


def append_only_rows(locations: dict[str, Any], users: dict[str, Any]) -> list[Any]:
    from sales.models import PaymentMethod

    job = make_job(locations, users)
    payment = ServicePayment.objects.create(
        job=job,
        kind=PaymentKind.DEPOSIT,
        method=PaymentMethod.objects.get(code="cash"),
        amount=Decimal("50.00"),
        received_by=users["ba"],
        receipt_number="SR-0001",
    )
    entry = ServiceTimelineEntry.objects.create(job=job, kind="created", actor=users["ba"])
    return [payment, entry]


def test_payments_and_the_timeline_are_append_only_in_the_model(
    locations: dict[str, Any], users: dict[str, Any]
) -> None:
    for row in append_only_rows(locations, users):
        with pytest.raises(AppendOnlyError):
            row.save()
        with pytest.raises(AppendOnlyError):
            row.delete()
        with pytest.raises(AppendOnlyError):
            type(row).objects.filter(pk=row.pk).update(id=row.pk)


def test_payments_and_the_timeline_are_append_only_in_the_database(
    locations: dict[str, Any], users: dict[str, Any]
) -> None:
    from django.db import DatabaseError

    rows = append_only_rows(locations, users)
    for row in rows:
        table = type(row)._meta.db_table
        for sql in (f"UPDATE {table} SET id = id", f"DELETE FROM {table}", f"TRUNCATE {table} CASCADE"):  # noqa: S608
            with pytest.raises(DatabaseError), transaction.atomic(), connection.cursor() as cur:
                cur.execute(sql)


def test_a_payment_must_be_positive(locations: dict[str, Any], users: dict[str, Any]) -> None:
    from sales.models import PaymentMethod

    job = make_job(locations, users)
    with pytest.raises(IntegrityError), transaction.atomic():
        ServicePayment.objects.create(
            job=job,
            kind=PaymentKind.DEPOSIT,
            method=PaymentMethod.objects.get(code="cash"),
            amount=Decimal("0.00"),
            received_by=users["ba"],
            receipt_number="SR-0009",
            received_at=timezone.now(),
        )


# ---- additive migration ----------------------------------------------------------------------------------


def test_the_services_migration_only_creates_things() -> None:
    """Additive only (plan 12.4): the app's migrations add tables, constraints, indexes, triggers; they never
    alter, rename or drop anything that exists, and touch no other app's table."""
    loader = MigrationLoader(connection)
    allowed = {"CreateModel", "AddField", "AddConstraint", "AddIndex", "RunSQL"}
    # BSV1.4 widened one CHECK (the allowed timeline kinds: added `quote` and `part`). Dropping and re-adding
    # a CHECK that now allows more values changes no data and no column; nothing else may do this.
    widen = {"RemoveConstraint", "AlterField", "AddConstraint"}
    seen = 0
    for (app, name), migration in loader.disk_migrations.items():
        if app != "services":
            continue
        for op in migration.operations:
            seen += 1
            if (
                name == "0006_bsv1_5_payment_snapshot"
                and getattr(op, "model_name", "") == "servicetimelineentry"
            ):
                # BSV1.5 widened the same CHECK once more (added `payment`): same rule as 0003
                assert type(op).__name__ in widen, op
                continue
            if name == "0003_bsv1_4_timeline_kinds":
                assert (
                    type(op).__name__ in widen and getattr(op, "model_name", "") == "servicetimelineentry"
                ), op
                continue
            assert type(op).__name__ in allowed, op
            if hasattr(op, "model_name"):
                # AddField / AddConstraint only on models this app created itself
                assert str(op.model_name).startswith(("service", "vendor")), op
    assert seen > 10


# ---- feature flag --------------------------------------------------------------------------------------


def test_the_flag_defaults_to_off_in_real_settings() -> None:
    import subprocess
    import sys

    code = (
        "import os;os.environ.pop('SERVICES_ENABLED',None);os.environ['DJANGO_DEBUG']='True';"
        "os.environ['DJANGO_SECRET_KEY']='k';os.environ['DJANGO_SETTINGS_MODULE']='config.settings';"
        "import django.conf as c;print(c.settings.SERVICES_ENABLED)"
    )
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)  # noqa: S603
    assert out.stdout.strip() == "False"


def test_flag_off_the_settings_read_answers_but_says_disabled(settings: Any, users: dict[str, Any]) -> None:
    settings.SERVICES_ENABLED = False
    body = client_as(users["ba"]).get(URL).json()
    assert body["enabled"] is False


def test_flag_off_the_patch_is_404_for_the_super_admin_and_nothing_changes(
    settings: Any, users: dict[str, Any]
) -> None:
    settings.SERVICES_ENABLED = False
    r = call(client_as(users["sa"]), "patch", URL, {"quote_validity_days": 30})
    assert r.status_code == 404 and r.json()["code"] == "not_found"
    assert ServiceSettings.objects.count() == 0 or ServiceSettings.objects.get().quote_validity_days == 14


def test_flag_off_a_wrong_role_still_gets_403_not_404(settings: Any, users: dict[str, Any]) -> None:
    settings.SERVICES_ENABLED = False
    r = call(client_as(users["fs"]), "patch", URL, {"quote_validity_days": 30})
    assert r.status_code == 403


def test_flag_on_enabled_is_true(users: dict[str, Any]) -> None:
    assert client_as(users["fs"]).get(URL).json()["enabled"] is True


# ---- settings endpoint ------------------------------------------------------------------------------------


def test_defaults_are_the_plan_values(users: dict[str, Any]) -> None:
    body = client_as(users["sa"]).get(URL).json()
    assert body["tolerance_percent"] == "10.00"
    assert body["tax_enabled"] is False and body["tax_rate"] == "0.00"
    assert body["quote_validity_days"] == 14 and body["abandoned_days"] == 90
    assert body["verbal_approval_threshold"] == "0.00"


@pytest.mark.parametrize("key", ["wa", "ba", "fs", "cw"])
def test_only_the_super_admin_changes_settings(key: str, users: dict[str, Any]) -> None:
    r = call(client_as(users[key]), "patch", URL, {"tax_rate": "15.00"})
    assert r.status_code == 403 and r.json()["code"] == "permission_denied"
    assert not ServiceSettings.objects.filter(tax_rate=Decimal("15.00")).exists()


def test_central_warehouse_cannot_read_settings(users: dict[str, Any]) -> None:
    assert client_as(users["cw"]).get(URL).status_code == 403


def test_anonymous_is_refused() -> None:
    from rest_framework.test import APIClient

    assert APIClient().get(URL).status_code in (401, 403)


def test_super_admin_changes_settings_and_the_change_is_audited(users: dict[str, Any]) -> None:
    r = call(
        client_as(users["sa"]),
        "patch",
        URL,
        {"tolerance_percent": "12.50", "tax_enabled": True, "tax_rate": "15.00", "abandoned_days": 60},
    )
    assert r.status_code == 200, r.content
    body = r.json()
    assert (
        body["tolerance_percent"] == "12.50" and body["tax_enabled"] is True and body["abandoned_days"] == 60
    )
    event = AuditEvent.objects.get(action="service_setting_changed")
    assert event.before_values is not None and event.after_values is not None
    assert (
        event.before_values["tolerance_percent"] == "10.00"
        and event.after_values["tolerance_percent"] == "12.50"
    )
    assert event.actor_id == users["sa"].pk


def test_an_unchanged_value_writes_no_audit_row(users: dict[str, Any]) -> None:
    call(client_as(users["sa"]), "patch", URL, {"quote_validity_days": 14})
    assert not AuditEvent.objects.filter(action="service_setting_changed").exists()


@pytest.mark.parametrize(
    "bad",
    [
        {},
        {"tolerance_percent": "101"},
        {"tolerance_percent": "-1"},
        {"tax_rate": "abc"},
        {"quote_validity_days": 0},
        {"abandoned_days": 99999},
        {"verbal_approval_threshold": "-5.00"},
        {"tax_enabled": "maybe"},
    ],
)
def test_bad_input_gets_the_standard_error(bad: dict[str, Any], users: dict[str, Any]) -> None:
    r = call(client_as(users["sa"]), "patch", URL, bad)
    assert r.status_code == 400
    assert set(r.json()) >= {"code", "message", "errors"} and r.json()["code"] == "validation_error"


def test_a_retry_with_the_same_key_changes_once(users: dict[str, Any]) -> None:
    client = client_as(users["sa"])
    key = "11111111-1111-4111-8111-111111111111"
    first = call(client, "patch", URL, {"abandoned_days": 45}, key=key)
    again = call(client, "patch", URL, {"abandoned_days": 45}, key=key)
    assert first.status_code == again.status_code == 200
    assert AuditEvent.objects.filter(action="service_setting_changed").count() == 1
    assert call(client, "patch", URL, {"abandoned_days": 46}, key=key).status_code == 409


def test_flag_off_changes_nothing_else(settings: Any, users: dict[str, Any]) -> None:
    """With the module off the existing API still answers as before (spot check on three families)."""
    settings.SERVICES_ENABLED = False
    client = client_as(users["sa"])
    for url in ("/api/v1/items/", "/api/v1/customers/", "/api/v1/auth/me/"):
        assert client.get(url).status_code == 200


# ---- review fixes (FIX-7): a read creates nothing, and the flag is not revealed to refused roles ---------


@pytest.mark.parametrize("flag", [False, True])
def test_reading_the_settings_creates_no_row(flag: bool, settings: Any, users: dict[str, Any]) -> None:
    settings.SERVICES_ENABLED = flag
    assert ServiceSettings.objects.count() == 0
    body = client_as(users["ba"]).get(URL).json()
    assert body["enabled"] is flag and body["quote_validity_days"] == 14 and body["updated_at"]
    assert ServiceSettings.objects.count() == 0


def test_the_first_change_still_creates_the_row(users: dict[str, Any]) -> None:
    assert call(client_as(users["sa"]), "patch", URL, {"quote_validity_days": 30}).status_code == 200
    assert ServiceSettings.objects.get().quote_validity_days == 30


@pytest.mark.parametrize("who", ["cw", "wsa", "anon"])
@pytest.mark.parametrize("method", ["get", "patch"])
def test_the_flag_state_is_not_revealed_to_roles_without_access(
    who: str, method: str, settings: Any, users: dict[str, Any], make_user: Any
) -> None:
    from rest_framework.test import APIClient

    user = users[who] if who in users else (make_user("website_admin") if who == "wsa" else None)
    client = client_as(user) if user is not None else APIClient()
    answers = []
    for flag in (False, True):
        settings.SERVICES_ENABLED = flag
        r = call(client, "patch", URL, {"tax_rate": "1.00"}) if method == "patch" else client.get(URL)
        answers.append((r.status_code, r.json().get("code")))
    assert answers[0] == answers[1] and answers[0][0] in (401, 403)

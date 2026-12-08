"""B17.4 (CR13): WA- and BA- login IDs for new and existing users; rename migration; sign-in; never reused."""

import re
from collections.abc import Iterator
from typing import Any

import pytest
from django.db import DatabaseError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from rest_framework.test import APIClient

from accounts.models import LoginIdSequence, RetiredLoginId, User
from accounts.services import create_user, login_prefix
from audit.models import AuditEvent
from config.append_only import AppendOnlyError
from tests.api import call, client_as
from tests.conftest import PASSWORD, login

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize(
    "roles, prefix",
    [
        (["super_admin"], "SA"),
        (["warehouse_admin"], "WA"),
        (["branch_admin"], "BA"),
        (["front_staff"], "USR"),
        (["central_warehouse"], "USR"),
        (["super_admin", "front_staff"], "SA"),
        (["front_staff", "warehouse_admin"], "WA"),
        ([], "USR"),
    ],
)
def test_prefix_follows_the_most_senior_role(roles: list[str], prefix: str) -> None:
    assert login_prefix(roles) == prefix


def test_new_users_get_ids_by_role_with_separate_counters(locations: dict[str, Any]) -> None:
    made = [
        create_user(full_name="A", role_codes=["warehouse_admin"], permanent_location=locations["wh"])[0],
        create_user(full_name="B", role_codes=["branch_admin"], permanent_location=locations["a"])[0],
        create_user(full_name="C", role_codes=["branch_admin"], permanent_location=locations["b"])[0],
        create_user(full_name="D", role_codes=["front_staff"])[0],
        create_user(full_name="E", role_codes=["super_admin"])[0],
        create_user(full_name="F", role_codes=["warehouse_admin"], permanent_location=locations["wh"])[0],
    ]
    assert [u.login_id for u in made] == ["WA-0001", "BA-0001", "BA-0002", "USR-0001", "SA-0001", "WA-0002"]
    assert all(re.fullmatch(r"(SA|WA|BA|USR)-\d{4,}", u.login_id) for u in made)


def test_the_database_accepts_wa_and_ba_and_still_refuses_other_shapes() -> None:
    User.objects.create(login_id="WA-0007", full_name="Ok")
    User.objects.create(login_id="BA-0007", full_name="Ok")
    for bad in ("XX-0001", "WA-1", "wa-0001", "WAX-0001"):
        with pytest.raises(DatabaseError), transaction.atomic():
            User.objects.create(login_id=bad, full_name="Bad")


def test_new_wa_and_ba_can_sign_in_in_any_letter_case(locations: dict[str, Any], api: APIClient) -> None:
    user, otp = create_user(
        full_name="Kofi",
        role_codes=["branch_admin"],
        permanent_location=locations["a"],
        one_time_password=PASSWORD,
    )
    assert user.login_id == "BA-0001"
    token = api.get("/api/v1/auth/csrf/").json()["csrf_token"]
    for raw in ("BA-0001", " ba-0001 "):
        resp = api.post(
            "/api/v1/auth/login/", {"login_id": raw, "password": otp}, format="json", HTTP_X_CSRFTOKEN=token
        )
        assert resp.status_code == 200 and resp.json()["user"]["login_id"] == "BA-0001"


def test_users_api_create_returns_the_role_id(users: dict[str, Any], locations: dict[str, Any]) -> None:
    sa = client_as(users["sa"])
    made = call(
        sa,
        "POST",
        "/api/v1/users/",
        {"full_name": "New WA", "roles": ["warehouse_admin"], "permanent_location_id": locations["wh"].pk},
    )
    assert made.status_code == 201, made.content
    assert re.fullmatch(r"WA-\d{4,}", made.json()["login_id"])


def test_the_id_still_cannot_be_changed_outside_the_rename() -> None:
    user, _ = create_user(full_name="Fixed", role_codes=["front_staff"])
    with pytest.raises(DatabaseError), transaction.atomic():
        User.objects.filter(pk=user.pk).update(login_id="WA-0099")
    with connection.cursor() as cursor:  # a stray switch value does not unlock it
        cursor.execute("SELECT set_config('app.login_id_rename', 'maybe', false)")
    with pytest.raises(DatabaseError), transaction.atomic():
        User.objects.filter(pk=user.pk).update(login_id="WA-0099")
    assert User.objects.get(pk=user.pk).login_id == "USR-0001"


def test_retired_ids_are_append_only_and_unique() -> None:
    user, _ = create_user(full_name="X", role_codes=["front_staff"])
    row = RetiredLoginId.objects.create(login_id="USR-0900", user=user, replaced_by="BA-0900")
    with pytest.raises(AppendOnlyError):
        row.save()
    with pytest.raises(DatabaseError), transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("UPDATE accounts_retiredloginid SET replaced_by='x'")
    with pytest.raises(DatabaseError), transaction.atomic():
        RetiredLoginId.objects.create(login_id="USR-0900", user=user, replaced_by="BA-0901")


# ---- the rename migration ---------------------------------------------------------------------------


OLD = [("accounts", "0005_login_id_sequence_no_truncate")]


def _migrate(targets: list[tuple[str, str]]) -> Any:
    executor = MigrationExecutor(connection)
    executor.migrate(targets)
    loader = MigrationExecutor(connection).loader
    others = [n for n in loader.graph.leaf_nodes() if n[0] not in {t[0] for t in targets}]
    return loader.project_state(targets + others).apps


@pytest.fixture
def old_apps() -> Iterator[Any]:
    yield _migrate(OLD)
    _migrate(MigrationExecutor(connection).loader.graph.leaf_nodes())


@pytest.mark.django_db(transaction=True)
def test_existing_wa_and_ba_users_are_renamed_and_nothing_else_moves(old_apps: Any) -> None:
    apps = old_apps
    U, Role, UR = (
        apps.get_model("accounts", "User"),
        apps.get_model("roles", "Role"),
        apps.get_model("roles", "UserRole"),
    )
    Location = apps.get_model("branches", "Location")
    Seq = apps.get_model("accounts", "LoginIdSequence")
    Audit = apps.get_model("audit", "AuditEvent")
    roles = {
        code: Role.objects.get_or_create(code=code, defaults={"name": code})[0]
        for code in ("super_admin", "warehouse_admin", "branch_admin", "front_staff", "central_warehouse")
    }
    wh = Location.objects.create(kind="warehouse", code="WH-R", name="Rename WH")
    br = Location.objects.create(kind="branch", code="BR-R", name="Rename BR")
    Seq.objects.update_or_create(prefix="USR", defaults={"last_number": 7})
    spec = [
        ("USR-0001", "warehouse_admin", wh),
        ("USR-0002", "branch_admin", br),
        ("USR-0003", "front_staff", None),
        ("USR-0004", "branch_admin", br),
        ("USR-0005", "central_warehouse", None),
        ("USR-0006", "warehouse_admin", wh),
    ]  # fmt: skip
    people = {}
    for login_id, role, where in spec:
        user = U.objects.create(
            login_id=login_id,
            full_name=f"P {login_id}",
            password="pbkdf2$keep",
            permanent_location=where,
            status="active",
            must_change_password=False,
        )
        UR.objects.create(user=user, role=roles[role])
        people[login_id] = user.pk
    sa = U.objects.create(login_id="SA-0001", full_name="Boss", password="x", status="active")
    UR.objects.create(user=sa, role=roles["super_admin"])
    both = U.objects.create(login_id="USR-0007", full_name="Odd", password="x", status="active")
    UR.objects.create(user=both, role=roles["super_admin"])
    UR.objects.create(user=both, role=roles["branch_admin"])
    Audit.objects.create(
        action="user_created", target_type="user", target_ref="USR-0001", actor_login_id="SA-0001"
    )
    usr_counter = Seq.objects.get(prefix="USR").last_number

    new_apps = _migrate(MigrationExecutor(connection).loader.graph.leaf_nodes())
    NU = new_apps.get_model("accounts", "User")
    ids = {pk: NU.objects.get(pk=pk).login_id for pk in people.values()}
    assert ids[people["USR-0001"]] == "WA-0001" and ids[people["USR-0006"]] == "WA-0002"
    assert ids[people["USR-0002"]] == "BA-0001" and ids[people["USR-0004"]] == "BA-0002"
    assert ids[people["USR-0003"]] == "USR-0003" and ids[people["USR-0005"]] == "USR-0005"
    assert (
        NU.objects.get(pk=sa.pk).login_id == "SA-0001" and NU.objects.get(pk=both.pk).login_id == "USR-0007"
    )
    # passwords, locations and roles are untouched
    kept = NU.objects.get(pk=people["USR-0001"])
    assert kept.password == "pbkdf2$keep" and kept.permanent_location_id == wh.pk and kept.status == "active"
    assert (
        new_apps.get_model("roles", "UserRole")
        .objects.filter(user_id=kept.pk, role__code="warehouse_admin")
        .exists()
    )
    # the old IDs are retired, unique and kept; counters moved only for WA and BA
    Retired = new_apps.get_model("accounts", "RetiredLoginId")
    assert sorted(Retired.objects.values_list("login_id", "replaced_by")) == [
        ("USR-0001", "WA-0001"), ("USR-0002", "BA-0001"), ("USR-0004", "BA-0002"), ("USR-0006", "WA-0002"),
    ]  # fmt: skip
    NS = new_apps.get_model("accounts", "LoginIdSequence")
    assert NS.objects.get(prefix="WA").last_number == 2 and NS.objects.get(prefix="BA").last_number == 2
    assert NS.objects.get(prefix="USR").last_number == usr_counter
    # one audit event per rename; the old audit row keeps its text
    NA = new_apps.get_model("audit", "AuditEvent")
    events = NA.objects.filter(action="login_id_changed")
    assert events.count() == 4 and events.get(target_ref="WA-0001").before_values["login_id"] == "USR-0001"
    assert NA.objects.filter(action="user_created", target_ref="USR-0001").count() == 1
    # the immutability trigger is back on, and the next new WA continues the counter
    with pytest.raises(DatabaseError), transaction.atomic():
        NU.objects.filter(pk=kept.pk).update(login_id="WA-0500")
    assert LoginIdSequence.objects.get(prefix="WA").last_number == 2


@pytest.mark.django_db(transaction=True)
def test_after_the_rename_the_old_id_does_not_sign_in_and_the_new_one_does(old_apps: Any) -> None:
    apps = old_apps
    U, Role, UR = (
        apps.get_model("accounts", "User"),
        apps.get_model("roles", "Role"),
        apps.get_model("roles", "UserRole"),
    )
    Location = apps.get_model("branches", "Location")
    from django.contrib.auth.hashers import make_password

    br = Location.objects.create(kind="branch", code="BR-S", name="Sign-in BR")
    user = U.objects.create(
        login_id="USR-0001",
        full_name="Ama",
        password=make_password(PASSWORD),
        permanent_location=br,
        status="active",
        must_change_password=False,
    )
    UR.objects.create(
        user=user, role=Role.objects.get_or_create(code="branch_admin", defaults={"name": "BA"})[0]
    )
    apps.get_model("accounts", "LoginIdSequence").objects.update_or_create(
        prefix="USR", defaults={"last_number": 1}
    )
    _migrate(MigrationExecutor(connection).loader.graph.leaf_nodes())
    client = APIClient()
    token = client.get("/api/v1/auth/csrf/").json()["csrf_token"]
    old = client.post(
        "/api/v1/auth/login/",
        {"login_id": "USR-0001", "password": PASSWORD},
        format="json",
        HTTP_X_CSRFTOKEN=token,
    )
    assert old.status_code in (400, 401), old.content
    resp = login(client, User.objects.get(pk=user.pk))
    assert resp.status_code == 200 and resp.json()["user"]["login_id"] == "BA-0001"
    # a new account never picks up a retired number
    fresh, _ = create_user(full_name="N", role_codes=["front_staff"])
    assert (
        fresh.login_id == "USR-0002" and not RetiredLoginId.objects.filter(login_id=fresh.login_id).exists()
    )
    assert AuditEvent.objects.filter(action="login_id_changed").count() == 1


@pytest.mark.django_db(transaction=True)
def test_the_rename_can_be_reversed(old_apps: Any) -> None:
    apps = old_apps
    U, Role, UR = (
        apps.get_model("accounts", "User"),
        apps.get_model("roles", "Role"),
        apps.get_model("roles", "UserRole"),
    )
    user = U.objects.create(login_id="USR-0001", full_name="Ama", password="x", status="active")
    UR.objects.create(
        user=user, role=Role.objects.get_or_create(code="warehouse_admin", defaults={"name": "WA"})[0]
    )
    _migrate(MigrationExecutor(connection).loader.graph.leaf_nodes())
    assert User.objects.get(pk=user.pk).login_id == "WA-0001"
    back = _migrate(OLD)
    assert back.get_model("accounts", "User").objects.get(pk=user.pk).login_id == "USR-0001"


@pytest.mark.django_db(transaction=True)
def test_reverse_then_reapply_reuses_the_retired_rows(old_apps: Any) -> None:
    apps = old_apps
    U, Role, UR = (
        apps.get_model("accounts", "User"),
        apps.get_model("roles", "Role"),
        apps.get_model("roles", "UserRole"),
    )
    people = []
    for login_id, code in (("USR-0001", "warehouse_admin"), ("USR-0002", "branch_admin")):
        user = U.objects.create(login_id=login_id, full_name=login_id, password="x", status="active")
        UR.objects.create(user=user, role=Role.objects.get_or_create(code=code, defaults={"name": code})[0])
        people.append(user.pk)
    leaf = MigrationExecutor(connection).loader.graph.leaf_nodes()
    _migrate(leaf)
    first = dict(User.objects.filter(pk__in=people).values_list("pk", "login_id"))
    assert sorted(first.values()) == ["BA-0001", "WA-0001"]
    back = _migrate([("accounts", "0006_b17_4_wa_ba_login_ids")])
    reverted = back.get_model("accounts", "User").objects.filter(pk__in=people)
    assert sorted(reverted.values_list("login_id", flat=True)) == ["USR-0001", "USR-0002"]
    assert RetiredLoginId.objects.count() == 2  # append-only: the rows stay
    _migrate(leaf)
    assert dict(User.objects.filter(pk__in=people).values_list("pk", "login_id")) == first
    assert sorted(RetiredLoginId.objects.values_list("login_id", "replaced_by")) == [
        ("USR-0001", "WA-0001"), ("USR-0002", "BA-0001"),
    ]  # fmt: skip
    assert LoginIdSequence.objects.get(prefix="WA").last_number == 1


# ---- old references still resolve ---------------------------------------------------------------------


def test_a_frozen_receipt_with_a_retired_staff_id_still_shows_the_name(locations: dict[str, Any]) -> None:
    from sales.receipts import with_staff_name

    user, _ = create_user(full_name="Ama Mensah", role_codes=["front_staff"])
    RetiredLoginId.objects.create(login_id="USR-0777", user=user, replaced_by=user.login_id)
    assert with_staff_name({"staff": "USR-0777"})["staff_name"] == "Ama Mensah"
    assert with_staff_name({"staff": user.login_id})["staff_name"] == "Ama Mensah"
    assert with_staff_name({"staff": "USR-9999"})["staff_name"] == ""


def test_audit_scope_still_finds_events_written_under_a_retired_id(users: dict[str, Any]) -> None:
    from audit.queries import sa_touching

    ba = users["ba"]
    RetiredLoginId.objects.create(login_id="USR-0555", user=ba, replaced_by=ba.login_id)
    old = AuditEvent.objects.create(
        action="user_updated", target_type="user", target_ref="USR-0555", actor_role="super_admin"
    )
    unrelated = AuditEvent.objects.create(
        action="user_updated", target_type="user", target_ref="USR-0556", actor_role="super_admin"
    )
    found = set(AuditEvent.objects.filter(sa_touching(ba.permanent_location_id)).values_list("pk", flat=True))
    assert old.pk in found and unrelated.pk not in found

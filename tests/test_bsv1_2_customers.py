# ruff: noqa: F811 (fixtures are imported by name and used as arguments)
"""BSV1.2 (CR16): service customers (the shared sales customer record), the service type catalogue, the
duplicate-phone warning, role and branch scoping. No hard delete anywhere."""

import json
import uuid
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from typing import Any

import pytest
from django.db import connection
from rest_framework.test import APIClient

from audit.models import AuditEvent
from config.errors import ApiError
from customers.models import Customer
from services import customers as rules
from services.models import ServiceCustomerBranch, ServiceCustomerProfile, ServiceType
from tests.api import call, client_as
from tests.test_api_matrix import w  # noqa: F401

pytestmark = pytest.mark.django_db
URL = "/api/v1/service-customers/"
TYPES = "/api/v1/service-types/"
BODY = {
    "name": "Ama Mensah",
    "phone": "0244123456",
    "email": "ama@example.com",
    "address": "12 Ring Rd",
    "notes": "VIP",
}


def as_role(users: dict[str, Any], locations: dict[str, Any], role: str, branch: str = "a") -> APIClient:
    """A logged-in client; Front Staff and Super Admin pick the working branch."""
    client = client_as(users[role])
    if role in ("fs", "sa"):
        r = call(client, "put", "/api/v1/working-branch/", {"branch_id": locations[branch].pk})
        assert r.status_code == 200, r.content
    return client


def register(client: APIClient, **over: Any) -> Any:
    return call(client, "post", URL, {**BODY, **over})


# ---- register ---------------------------------------------------------------------------------------------


@pytest.mark.parametrize("role", ["sa", "wa", "ba", "fs"])
def test_every_services_role_registers_a_customer(
    role: str, users: dict[str, Any], locations: dict[str, Any]
) -> None:
    r = register(as_role(users, locations, role))
    assert r.status_code == 201, r.content
    body = r.json()
    assert body["phone"] == "+233244123456" and body["reference"].startswith("CUS-")
    assert body["address"] == "12 Ring Rd" and body["notes"] == "VIP" and body["archived"] is False
    assert Customer.objects.count() == 1 and ServiceCustomerProfile.objects.count() == 1


@pytest.mark.parametrize("who", ["cw", "wsa"])
def test_roles_without_services_are_refused(who: str, users: dict[str, Any], make_user: Any) -> None:
    user = make_user("website_admin") if who == "wsa" else users[who]
    client = client_as(user)
    assert register(client).status_code == 403
    assert client.get(URL).status_code == 403
    assert Customer.objects.count() == 0


def test_a_branch_registration_links_the_customer_to_the_branch(
    users: dict[str, Any], locations: dict[str, Any]
) -> None:
    register(as_role(users, locations, "ba"))
    link = ServiceCustomerBranch.objects.get()
    assert link.location_id == locations["a"].pk


def test_front_staff_without_a_working_branch_cannot_register(users: dict[str, Any]) -> None:
    r = register(client_as(users["fs"]))
    assert r.status_code == 400 and r.json()["errors"][0]["field"] == "location_id"


def test_the_new_customer_is_audited_without_personal_details(
    users: dict[str, Any], locations: dict[str, Any]
) -> None:
    register(as_role(users, locations, "ba"))
    event = AuditEvent.objects.get(action="customer_created")
    blob = json.dumps([event.before_values, event.after_values, event.target_ref])
    for personal in ("Ama", "0244", "233244", "example.com", "Ring"):
        assert personal not in blob
    assert event.after_values == {"source": "service", "has_email": True}


@pytest.mark.parametrize(
    "bad",
    [
        {"name": ""},
        {"name": "x" * 201},
        {"phone": "abc"},
        {"phone": "123"},
        {"email": "not-an-email"},
        {"address": "x" * 301},
        {"notes": "x" * 2001},
        {"consent_text": "x" * 2001},
    ],
)
def test_bad_input_is_the_standard_400(
    bad: dict[str, Any], users: dict[str, Any], locations: dict[str, Any]
) -> None:
    r = register(as_role(users, locations, "ba"), **bad)
    assert r.status_code == 400 and r.json()["code"] == "validation_error"
    assert Customer.objects.count() == 0


def test_a_retry_with_the_same_key_creates_one_customer(
    users: dict[str, Any], locations: dict[str, Any]
) -> None:
    client, key = as_role(users, locations, "ba"), uuid.uuid4()
    first = call(client, "post", URL, BODY, key=key)
    again = call(client, "post", URL, BODY, key=key)
    assert first.status_code == again.status_code == 201 and first.json() == again.json()
    assert Customer.objects.count() == 1


def test_flag_off_the_whole_area_is_404(
    settings: Any, users: dict[str, Any], locations: dict[str, Any]
) -> None:
    client = as_role(users, locations, "ba")
    settings.SERVICES_ENABLED = False
    assert client.get(URL).status_code == 404
    assert register(client).status_code == 404
    assert client.get(TYPES).status_code == 404
    assert Customer.objects.count() == 0


# ---- duplicate phone --------------------------------------------------------------------------------------


def test_the_same_phone_in_any_format_warns_and_names_the_existing_customer(
    users: dict[str, Any], locations: dict[str, Any]
) -> None:
    first = register(as_role(users, locations, "ba")).json()
    for phone in ("0244123456", "+233 24 412 3456", "233244123456"):
        r = register(as_role(users, locations, "ba"), phone=phone, name="Other Name")
        assert r.status_code == 409 and r.json()["code"] == "duplicate_phone", phone
        assert first["reference"] in r.json()["message"]
    assert Customer.objects.count() == 1


def test_use_existing_links_the_known_customer_to_another_branch(
    users: dict[str, Any], locations: dict[str, Any]
) -> None:
    made = register(as_role(users, locations, "ba")).json()
    other_ba = users["ba"]  # the factory has one BA; use the Front Staff of branch B instead
    del other_ba
    fs_b = as_role(users, locations, "fs", "b")
    assert fs_b.get(f"{URL}{made['id']}/").status_code == 404  # not visible yet
    r = register(fs_b, use_existing=True, name="Different Typed Name")
    assert r.status_code == 200 and r.json()["id"] == made["id"] and r.json()["name"] == "Ama Mensah"
    assert fs_b.get(f"{URL}{made['id']}/").status_code == 200
    assert Customer.objects.count() == 1 and ServiceCustomerBranch.objects.count() == 2
    assert AuditEvent.objects.filter(action="service_customer_linked").count() == 1


def test_use_existing_across_branches_leaks_no_private_details(
    users: dict[str, Any], locations: dict[str, Any]
) -> None:
    """FIX-4: linking by phone shows the other branch's customer by name only (OQ-BSV1-2), never the email,
    address or notes, neither in the answer nor in later reads by the linking branch."""
    made = register(as_role(users, locations, "ba")).json()
    assert made["email"] == "ama@example.com" and made["address"] == "12 Ring Rd"
    fs_b = as_role(users, locations, "fs", "b")
    r = register(fs_b, use_existing=True)
    assert r.status_code == 200
    for body in (
        r.json(),
        fs_b.get(f"{URL}{made['id']}/").json(),
        next(c for c in fs_b.get(URL).json()["results"] if c["id"] == made["id"]),
    ):
        assert body["name"] == "Ama Mensah" and body["reference"] == made["reference"]
        assert body["email"] == "" and body["address"] == "" and body["notes"] == ""
    text = json.dumps([r.json(), fs_b.get(f"{URL}{made['id']}/").json()])
    assert "ama@example.com" not in text and "12 Ring Rd" not in text and "VIP" not in text
    # the owning branch and the all-branch roles still see everything
    for who in ("ba", "sa", "wa"):
        full = as_role(users, locations, who).get(f"{URL}{made['id']}/").json()
        assert full["email"] == "ama@example.com" and full["address"] == "12 Ring Rd", who


def test_a_linked_branch_registering_its_own_customer_still_sees_all_of_it(
    users: dict[str, Any], locations: dict[str, Any]
) -> None:
    fs_b = as_role(users, locations, "fs", "b")
    made = register(fs_b, phone="0244777666").json()
    assert made["address"] == "12 Ring Rd" and fs_b.get(f"{URL}{made['id']}/").json()["notes"] == "VIP"


def test_use_existing_on_a_new_phone_just_creates(users: dict[str, Any], locations: dict[str, Any]) -> None:
    r = register(as_role(users, locations, "ba"), use_existing=True)
    assert r.status_code == 201


def test_an_archived_customer_cannot_be_reused_or_registered_again(
    users: dict[str, Any], locations: dict[str, Any]
) -> None:
    made = register(as_role(users, locations, "ba")).json()
    assert (
        call(as_role(users, locations, "sa"), "patch", f"{URL}{made['id']}/", {"archived": True}).status_code
        == 200
    )
    for flag in (False, True):
        r = register(as_role(users, locations, "ba"), use_existing=flag)
        assert r.status_code == 409 and r.json()["code"] == "customer_archived"


def test_a_sale_customer_is_the_same_record(w: dict[str, Any]) -> None:
    """Owner decision 7: registering the phone of a customer who bought in store finds that person."""
    from tests.test_bsv1_2_customers import as_role as _  # noqa: F401  (documented import)

    sa = client_as(w["users"]["sa"])
    call(sa, "put", "/api/v1/working-branch/", {"branch_id": w["a"].pk})
    r = call(sa, "post", URL, {"name": "Ama Mensah", "phone": "0244123456"})
    assert r.status_code == 409 and r.json()["code"] == "duplicate_phone"
    assert Customer.objects.count() == 1


@pytest.mark.django_db(transaction=True)
def test_two_clerks_registering_one_new_phone_make_one_customer(
    users: dict[str, Any], locations: dict[str, Any]
) -> None:
    barrier = Barrier(2)

    def go(_: int) -> str:
        try:
            barrier.wait()
            _customer, created = rules.register_customer(
                None, users["ba"], None, {"name": "Kojo", "phone": "0244999888"}, use_existing=True
            )
            return "created" if created else "found"
        except ApiError:
            return "refused"
        finally:
            connection.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = sorted(pool.map(go, range(2)))
    assert results == ["created", "found"]
    assert Customer.objects.filter(phone="+233244999888").count() == 1


# ---- scope ------------------------------------------------------------------------------------------------


def test_branch_staff_see_only_their_branch_while_admins_see_all(
    users: dict[str, Any], locations: dict[str, Any]
) -> None:
    at_a = register(as_role(users, locations, "ba"), phone="0244000001", name="Kwame").json()
    at_b = register(as_role(users, locations, "fs", "b"), phone="0244000002", name="Efua").json()
    ba, fs_b = client_as(users["ba"]), as_role(users, locations, "fs", "b")

    def ids(client: APIClient) -> set[int]:
        return {r["id"] for r in client.get(URL).json()["results"]}

    assert ids(ba) == {at_a["id"]} and ids(fs_b) == {at_b["id"]}
    assert ids(as_role(users, locations, "sa")) == {at_a["id"], at_b["id"]}
    assert ids(client_as(users["wa"])) == {at_a["id"], at_b["id"]}
    assert ba.get(f"{URL}{at_b['id']}/").status_code == 404  # not 403
    assert call(ba, "patch", f"{URL}{at_b['id']}/", {"notes": "x"}).status_code == 404
    assert ba.get(f"{URL}999999/").json() == ba.get(f"{URL}{at_b['id']}/").json()


def test_a_customer_with_a_sale_at_the_branch_is_visible_there(w: dict[str, Any]) -> None:
    ba = client_as(w["users"]["ba"])  # branch A, where the world's sale was made
    ids = {r["id"] for r in ba.get(URL).json()["results"]}
    assert w["customer"] in ids


def test_search_and_archive_filters_and_paging(users: dict[str, Any], locations: dict[str, Any]) -> None:
    ba = as_role(users, locations, "ba")
    for i in range(3):
        register(ba, phone=f"024400010{i}", name=f"Person {i}")
    sa = as_role(users, locations, "sa")
    first = ba.get(URL, {"search": "Person 1"}).json()["results"]
    assert [r["name"] for r in first] == ["Person 1"]
    assert len(ba.get(URL, {"search": "2440001"}).json()["results"]) == 3
    assert ba.get(URL, {"page_size": 2}).json()["count"] == 3
    call(sa, "patch", f"{URL}{first[0]['id']}/", {"archived": True})
    assert len(ba.get(URL).json()["results"]) == 2
    assert [r["name"] for r in ba.get(URL, {"archived": "true"}).json()["results"]] == ["Person 1"]
    assert len(ba.get(URL, {"archived": "all"}).json()["results"]) == 3


def test_erased_customers_are_never_listed(users: dict[str, Any], locations: dict[str, Any]) -> None:
    made = register(as_role(users, locations, "ba")).json()
    from django.utils import timezone

    Customer.objects.filter(pk=made["id"]).update(erased_at=timezone.now())
    assert as_role(users, locations, "sa").get(URL).json()["results"] == []


# ---- edit -------------------------------------------------------------------------------------------------


def test_name_and_email_need_customers_edit_so_only_sa_and_wa(
    users: dict[str, Any], locations: dict[str, Any]
) -> None:
    made = register(as_role(users, locations, "ba")).json()
    url = f"{URL}{made['id']}/"
    for who in ("ba",):
        r = call(client_as(users[who]), "patch", url, {"name": "New"})
        assert r.status_code == 403 and r.json()["code"] == "permission_denied"
    r = call(client_as(users["wa"]), "patch", url, {"name": "New Name", "email": "n@example.com"})
    assert r.status_code == 200 and r.json()["name"] == "New Name" and r.json()["email"] == "n@example.com"


def test_address_and_notes_can_be_edited_by_branch_staff_in_scope(
    users: dict[str, Any], locations: dict[str, Any]
) -> None:
    made = register(as_role(users, locations, "ba")).json()
    r = call(
        as_role(users, locations, "ba"), "patch", f"{URL}{made['id']}/", {"address": "9 New St", "notes": ""}
    )
    assert r.status_code == 200 and r.json()["address"] == "9 New St" and r.json()["notes"] == ""


def test_archive_and_restore_are_admin_only_and_never_delete(
    users: dict[str, Any], locations: dict[str, Any]
) -> None:
    made = register(as_role(users, locations, "ba")).json()
    url = f"{URL}{made['id']}/"
    assert call(as_role(users, locations, "ba"), "patch", url, {"archived": True}).status_code == 403
    sa = as_role(users, locations, "sa")
    assert call(sa, "patch", url, {"archived": True}).json()["archived"] is True
    assert call(sa, "patch", url, {"archived": False}).json()["archived"] is False
    assert call(sa, "delete", url).status_code == 405
    assert Customer.objects.count() == 1


def test_edits_are_audited_by_field_name_only(users: dict[str, Any], locations: dict[str, Any]) -> None:
    made = register(as_role(users, locations, "ba")).json()
    call(
        client_as(users["wa"]), "patch", f"{URL}{made['id']}/", {"name": "Secret Newname", "notes": "private"}
    )
    event = AuditEvent.objects.get(action="service_customer_updated")
    assert event.after_values is not None and event.before_values is not None
    assert sorted(event.after_values["fields"]) == ["name", "notes"]
    assert "Secret" not in json.dumps([event.before_values, event.after_values])


@pytest.mark.parametrize("bad", [{}, {"name": ""}, {"email": "bad"}, {"address": "x" * 301}])
def test_bad_edits_are_400(bad: dict[str, Any], users: dict[str, Any], locations: dict[str, Any]) -> None:
    made = register(as_role(users, locations, "ba")).json()
    r = call(client_as(users["wa"]), "patch", f"{URL}{made['id']}/", bad)
    assert r.status_code == 400


def test_an_unchanged_edit_writes_no_audit_row(users: dict[str, Any], locations: dict[str, Any]) -> None:
    made = register(as_role(users, locations, "ba")).json()
    call(as_role(users, locations, "ba"), "patch", f"{URL}{made['id']}/", {"notes": "VIP"})
    assert not AuditEvent.objects.filter(action="service_customer_updated").exists()


def test_the_phone_cannot_be_edited(users: dict[str, Any], locations: dict[str, Any]) -> None:
    made = register(as_role(users, locations, "ba")).json()
    r = call(client_as(users["wa"]), "patch", f"{URL}{made['id']}/", {"phone": "0244555555"})
    assert r.status_code == 400
    assert Customer.objects.get(pk=made["id"]).phone == "+233244123456"


# ---- service types ----------------------------------------------------------------------------------------


def test_every_services_role_reads_the_catalogue(users: dict[str, Any], locations: dict[str, Any]) -> None:
    for role in ("sa", "wa", "ba", "fs"):
        rows = as_role(users, locations, role).get(TYPES).json()["results"]
        assert {r["name"] for r in rows} >= {"Repair", "Installation"}


def test_only_sa_and_wa_manage_the_catalogue(users: dict[str, Any], locations: dict[str, Any]) -> None:
    body = {
        "name": "Screen swap",
        "suggested_min": "50.00",
        "suggested_max": "300.00",
        "default_warranty_days": 30,
    }
    for role in ("ba", "fs", "cw"):
        client = as_role(users, locations, role) if role != "cw" else client_as(users["cw"])
        assert call(client, "post", TYPES, body).status_code == 403
    for role in ("sa", "wa"):
        body = {**body, "name": f"Screen swap {role}"}
        r = call(client_as(users[role]), "post", TYPES, body)
        assert r.status_code == 201, r.content
        assert r.json()["suggested_min"] == "50.00" and r.json()["default_warranty_days"] == 30
    assert AuditEvent.objects.filter(action="service_type_created").count() == 2


def test_names_are_unique_in_any_letter_case(users: dict[str, Any]) -> None:
    client = client_as(users["sa"])
    assert call(client, "post", TYPES, {"name": "repair"}).status_code == 409
    other = call(client, "post", TYPES, {"name": "Board repair"}).json()
    r = call(client, "patch", f"{TYPES}{other['id']}/", {"name": "REPAIR"})
    assert r.status_code == 409 and r.json()["code"] == "conflict"
    assert (
        call(client, "patch", f"{TYPES}{other['id']}/", {"name": "board repair"}).status_code == 200
    )  # itself


@pytest.mark.parametrize(
    "bad",
    [
        {"name": ""},
        {"name": "x" * 61},
        {"name": "T", "suggested_min": "9.00", "suggested_max": "1.00"},
        {"name": "T", "suggested_min": "-1.00"},
        {"name": "T", "min_deposit_percent": "101"},
        {"name": "T", "default_warranty_days": -1},
        {},
    ],
)
def test_bad_type_input_is_400(bad: dict[str, Any], users: dict[str, Any]) -> None:
    assert call(client_as(users["sa"]), "post", TYPES, bad).status_code == 400


def test_edit_deactivate_filter_and_no_delete(users: dict[str, Any]) -> None:
    sa = client_as(users["sa"])
    repair = ServiceType.objects.get(name="Repair")
    r = call(sa, "patch", f"{TYPES}{repair.pk}/", {"is_active": False, "min_deposit_percent": "20.00"})
    assert (
        r.status_code == 200 and r.json()["is_active"] is False and r.json()["min_deposit_percent"] == "20.00"
    )
    assert "Repair" not in {t["name"] for t in sa.get(TYPES, {"active": "true"}).json()["results"]}
    assert [t["name"] for t in sa.get(TYPES, {"active": "false"}).json()["results"]] == ["Repair"]
    assert call(sa, "delete", f"{TYPES}{repair.pk}/").status_code == 405
    event = AuditEvent.objects.get(action="service_type_updated")
    assert event.before_values is not None and event.after_values is not None
    assert event.before_values["is_active"] is True and event.after_values["is_active"] is False


def test_a_range_edit_is_checked_against_the_stored_other_end(users: dict[str, Any]) -> None:
    sa = client_as(users["sa"])
    made = call(
        sa, "post", TYPES, {"name": "Ranged", "suggested_min": "10.00", "suggested_max": "20.00"}
    ).json()
    assert call(sa, "patch", f"{TYPES}{made['id']}/", {"suggested_min": "30.00"}).status_code == 400
    assert call(sa, "patch", f"{TYPES}{made['id']}/", {"suggested_max": "5.00"}).status_code == 400


def test_type_read_and_unknown_and_empty_edit(users: dict[str, Any]) -> None:
    sa = client_as(users["sa"])
    repair = ServiceType.objects.get(name="Repair")
    assert sa.get(f"{TYPES}{repair.pk}/").json()["name"] == "Repair"
    assert sa.get(f"{TYPES}999999/").status_code == 404
    assert call(sa, "patch", f"{TYPES}999999/", {"name": "x"}).status_code == 404
    assert call(sa, "patch", f"{TYPES}{repair.pk}/", {}).status_code == 400
    assert call(sa, "patch", f"{TYPES}{repair.pk}/", {"description": repair.description}).status_code == 200
    assert not AuditEvent.objects.filter(action="service_type_updated").exists()


def test_the_catalogue_is_never_personal(users: dict[str, Any]) -> None:
    assert APIClient().get(TYPES).status_code in (401, 403)

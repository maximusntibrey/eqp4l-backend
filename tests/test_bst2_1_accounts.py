"""BST2.1 (CR17): customer accounts: phone plus SMS code, separate from staff auth, enumeration safe.

Written from docs/STOREFRONT_PLAN.md sections 2 (decisions 11, 14), 5.2 and 10 and the build defaults recorded
in tasks.md OQ-BST2-1 to OQ-BST2-3, not from the code under test. The SMS goes through the fake adapter; no
provider key exists anywhere."""

import re
import threading
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from io import StringIO
from typing import Any

import pytest
from django.core.management import call_command
from django.db import connection
from django.utils import timezone
from rest_framework.test import APIClient

from audit.models import AuditEvent
from customers.models import Customer
from customers.phone import normalise_phone
from shop_accounts.models import ShopAddress, ShopCode, ShopCustomer, ShopSession
from shop_accounts.sms import FakeSmsAdapter, SmsError
from tests.api import client_as

pytestmark = pytest.mark.django_db
BASE = "/api/v1/shop/"
PHONE = "0241234567"
CANON = "+233241234567"
OTHER = "+233551112222"


@pytest.fixture(autouse=True)
def _outbox() -> Iterator[None]:
    FakeSmsAdapter.outbox.clear()
    yield
    FakeSmsAdapter.outbox.clear()


def post(client: APIClient, path: str, body: Any = None, **extra: Any) -> Any:
    return client.post(BASE + path, body or {}, format="json", **extra)


def authed(token: str) -> APIClient:
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Customer {token}")
    return client


def last_code(phone: str = CANON) -> str:
    messages = [m for m in FakeSmsAdapter.outbox if m.to == phone]
    match = re.search(r"\b(\d{6})\b", messages[-1].text)
    assert match is not None
    return match.group(1)


def ask(phone: str = PHONE, **extra: Any) -> Any:
    return post(APIClient(), "auth/request-code/", {"phone": phone, **extra})


def sign_in(phone: str = PHONE, name: str = "Ama Mensah", **extra: Any) -> dict[str, Any]:
    assert ask(phone).status_code == 202
    code = last_code(normalise_phone(phone))
    r = post(APIClient(), "auth/verify-code/", {"phone": phone, "code": code, "name": name, **extra})
    assert r.status_code == 200, r.content
    body: dict[str, Any] = r.json()
    return body


def age_codes(customer: ShopCustomer, seconds: int = 120) -> None:
    """Make every code older (so the resend gap has passed) without touching expiry."""
    ShopCode.objects.filter(customer=customer).update(created_at=timezone.now() - timedelta(seconds=seconds))


# ---- request a code ---------------------------------------------------------------------------------------


def test_asking_for_a_code_creates_an_unverified_account_and_sends_one_text() -> None:
    r = ask("024 123 4567", name="Ama Mensah")
    assert r.status_code == 202 and r.json()["status"] == "code_sent"
    customer = ShopCustomer.objects.get()
    assert customer.phone == CANON and customer.name == "Ama Mensah" and not customer.is_verified
    assert len(FakeSmsAdapter.outbox) == 1 and FakeSmsAdapter.outbox[0].to == CANON
    assert re.search(r"\b\d{6}\b", FakeSmsAdapter.outbox[0].text)


def test_the_code_is_stored_only_as_a_hash_and_is_bound_to_the_phone() -> None:
    from shop_accounts.services import code_hash

    ask()
    code = last_code()
    row = ShopCode.objects.get()
    assert code not in row.code_hash and row.code_hash == code_hash(CANON, code)
    assert code_hash(CANON, code) != code_hash(OTHER, code)
    assert row.expires_at - row.created_at <= timedelta(minutes=10, seconds=1)


@pytest.mark.parametrize("phone", ["", "abc", "12345", "0111234567", "+1", "024 123 456"])
def test_a_bad_phone_is_400_on_the_phone_field(phone: str) -> None:
    r = ask(phone)
    assert r.status_code == 400 and r.json()["errors"][0]["field"] == "phone"
    assert not ShopCustomer.objects.exists() and not FakeSmsAdapter.outbox


def test_the_answer_is_identical_for_a_new_a_known_and_a_verified_phone(settings: Any) -> None:
    settings.SHOP_CODE_RESEND_SECONDS = 0
    new = ask("0241234567")
    sign_in("0241234567")
    age_codes(ShopCustomer.objects.get())
    known = ask("0241234567")
    other = ask("0551112222")
    assert new.status_code == known.status_code == other.status_code == 202
    assert new.json() == known.json() == other.json()


def test_every_refusal_to_verify_looks_the_same() -> None:
    """Unknown phone, wrong code, expired code, used code and a locked account: one answer, byte for byte."""
    ask("0241234567")
    good = last_code()
    answers = []
    answers.append(
        post(APIClient(), "auth/verify-code/", {"phone": "0551112222", "code": "123456"})
    )  # unknown
    answers.append(post(APIClient(), "auth/verify-code/", {"phone": PHONE, "code": "000000"}))  # wrong
    ShopCode.objects.update(expires_at=timezone.now() - timedelta(seconds=1))
    answers.append(
        post(APIClient(), "auth/verify-code/", {"phone": PHONE, "code": good, "name": "A"})
    )  # expired
    ShopCustomer.objects.update(locked_until=timezone.now() + timedelta(minutes=5))
    answers.append(
        post(APIClient(), "auth/verify-code/", {"phone": PHONE, "code": good, "name": "A"})
    )  # locked
    assert {a.status_code for a in answers} == {400}
    assert len({a.content for a in answers}) == 1
    assert answers[0].json()["code"] == "invalid_code"


def test_an_sms_failure_is_a_503_and_leaves_nothing_behind(monkeypatch: Any) -> None:
    def boom(self: Any, to: str, text: str) -> None:
        raise SmsError("down")

    monkeypatch.setattr(FakeSmsAdapter, "send", boom)
    r = ask()
    assert r.status_code == 503 and r.json()["code"] == "sms_unavailable"
    assert not ShopCustomer.objects.exists() and not ShopCode.objects.exists()


def test_the_hubtel_adapter_is_not_wired_and_fails_loudly(settings: Any) -> None:
    settings.SHOP_SMS_BACKEND = "hubtel"
    assert ask().status_code == 503
    settings.SHOP_SMS_BACKEND = "nonsense"
    assert ask().status_code == 503
    assert not ShopCode.objects.exists()


# ---- throttles ---------------------------------------------------------------------------------------------


def test_a_second_code_within_a_minute_sends_nothing_and_answers_the_same() -> None:
    """FIX-1: a throttled phone answers exactly like a new one (no 429), so recent activity does not leak."""
    first = ask()
    assert first.status_code == 202
    r = ask()
    assert r.status_code == 202 and r.json() == first.json()
    assert len(FakeSmsAdapter.outbox) == 1
    age_codes(ShopCustomer.objects.get())
    assert ask().status_code == 202
    assert len(FakeSmsAdapter.outbox) == 2


def test_a_throttled_phone_looks_the_same_from_another_address_as_a_new_phone() -> None:
    a, b = APIClient(REMOTE_ADDR="10.1.1.1"), APIClient(REMOTE_ADDR="10.2.2.2")
    assert post(a, "auth/request-code/", {"phone": PHONE}).status_code == 202
    again = post(b, "auth/request-code/", {"phone": PHONE})
    brand_new = post(b, "auth/request-code/", {"phone": "0551112222"})
    assert (
        (again.status_code, again.json()) == (brand_new.status_code, brand_new.json()) == (202, again.json())
    )
    assert "Retry-After" not in again
    assert [m.to for m in FakeSmsAdapter.outbox] == [CANON, OTHER]


def test_a_phone_gets_at_most_five_codes_an_hour(settings: Any) -> None:
    settings.SHOP_CODE_RESEND_SECONDS = 0
    for _ in range(5):
        assert ask().status_code == 202
    r = ask()
    assert r.status_code == 202 and r.json()["status"] == "code_sent"
    assert len(FakeSmsAdapter.outbox) == 5


def test_the_same_limits_apply_to_a_phone_nobody_has_used_before(settings: Any) -> None:
    settings.SHOP_CODE_RESEND_SECONDS = 0
    results = [ask("0551112222").status_code for _ in range(6)]
    assert results == [202] * 6
    assert len(FakeSmsAdapter.outbox) == 5


def test_sign_in_calls_are_limited_per_address(settings: Any) -> None:
    settings.THROTTLE_RATES = {**settings.THROTTLE_RATES, "shop_auth": "4/hour"}
    codes = [
        post(APIClient(), "auth/verify-code/", {"phone": PHONE, "code": "123456"}).status_code
        for _ in range(5)
    ]
    assert codes == [400, 400, 400, 400, 429]


# ---- verify and sign in -----------------------------------------------------------------------------------


def test_a_good_code_verifies_the_phone_and_opens_a_session() -> None:
    body = sign_in()
    assert body["customer"]["phone"] == CANON and body["customer"]["phone_verified"] is True
    assert body["customer"]["name"] == "Ama Mensah" and body["customer"]["reference"].startswith("SHC-")
    token = body["token"]
    assert len(token) >= 40 and token not in str(ShopSession.objects.values())  # only a hash is stored
    me = authed(token).get(BASE + "me/")
    assert me.status_code == 200 and me.json()["phone"] == CANON


def test_a_code_works_once() -> None:
    ask()
    code = last_code()
    assert (
        post(APIClient(), "auth/verify-code/", {"phone": PHONE, "code": code, "name": "A"}).status_code == 200
    )
    again = post(APIClient(), "auth/verify-code/", {"phone": PHONE, "code": code})
    assert again.status_code == 400 and again.json()["code"] == "invalid_code"


def test_a_new_account_must_give_a_name_and_the_code_is_not_spent() -> None:
    ask()
    code = last_code()
    r = post(APIClient(), "auth/verify-code/", {"phone": PHONE, "code": code})
    assert r.status_code == 400 and r.json()["errors"][0]["field"] == "name"
    assert not ShopCustomer.objects.get().is_verified
    assert (
        post(APIClient(), "auth/verify-code/", {"phone": PHONE, "code": code, "name": "Kofi"}).status_code
        == 200
    )


def test_a_returning_customer_needs_no_name() -> None:
    sign_in()
    age_codes(ShopCustomer.objects.get())
    assert ask().status_code == 202
    r = post(APIClient(), "auth/verify-code/", {"phone": PHONE, "code": last_code()})
    assert r.status_code == 200 and r.json()["customer"]["name"] == "Ama Mensah"
    assert ShopSession.objects.count() == 2


@pytest.mark.parametrize("code", ["12345", "1234567", "abcdef", "", "12 456"])
def test_a_malformed_code_is_400_validation(code: str) -> None:
    ask()
    r = post(APIClient(), "auth/verify-code/", {"phone": PHONE, "code": code})
    assert r.status_code == 400 and r.json()["code"] == "validation_error"


def test_an_expired_code_is_refused() -> None:
    ask()
    code = last_code()
    ShopCode.objects.update(expires_at=timezone.now() - timedelta(seconds=1))
    assert (
        post(APIClient(), "auth/verify-code/", {"phone": PHONE, "code": code, "name": "A"}).status_code == 400
    )


def test_five_wrong_guesses_kill_the_code_and_lock_the_account_then_it_heals() -> None:
    ask()
    code = last_code()
    wrong = "000000" if code != "000000" else "111111"
    for _ in range(5):
        assert post(APIClient(), "auth/verify-code/", {"phone": PHONE, "code": wrong}).status_code == 400
    customer = ShopCustomer.objects.get()
    assert customer.locked_until is not None and customer.locked_until > timezone.now()
    # the right code is refused during the lockout, in the same words
    r = post(APIClient(), "auth/verify-code/", {"phone": PHONE, "code": code, "name": "A"})
    assert r.status_code == 400 and r.json()["code"] == "invalid_code"
    assert not customer.is_verified
    # the lockout ends; the dead code stays dead; a fresh one works
    ShopCustomer.objects.update(locked_until=timezone.now() - timedelta(seconds=1))
    assert (
        post(APIClient(), "auth/verify-code/", {"phone": PHONE, "code": code, "name": "A"}).status_code == 400
    )
    age_codes(customer)
    ask()
    assert (
        post(APIClient(), "auth/verify-code/", {"phone": PHONE, "code": last_code(), "name": "A"}).status_code
        == 200
    )
    customer.refresh_from_db()
    assert customer.failed_attempts == 0 and customer.locked_until is None


def test_wrong_guesses_on_a_code_stop_at_the_limit_even_without_a_lockout(settings: Any) -> None:
    settings.SHOP_LOCKOUT_AFTER = 100
    ask()
    code = last_code()
    wrong = "000000" if code != "000000" else "111111"
    for _ in range(5):
        post(APIClient(), "auth/verify-code/", {"phone": PHONE, "code": wrong})
    assert (
        post(APIClient(), "auth/verify-code/", {"phone": PHONE, "code": code, "name": "A"}).status_code == 400
    )


def test_a_new_code_replaces_the_old_one() -> None:
    ask()
    old = last_code()
    age_codes(ShopCustomer.objects.get())
    ask()
    new = last_code()
    assert old and new
    r = post(APIClient(), "auth/verify-code/", {"phone": PHONE, "code": new, "name": "A"})
    assert r.status_code == 200


def test_sign_in_links_the_in_store_customer_with_the_same_verified_number() -> None:
    pos = Customer.objects.create(phone=CANON, name="Ama Mensah (shop)")
    body = sign_in()
    assert body["customer"]["in_store_customer"] == pos.reference
    assert ShopCustomer.objects.get().pos_customer_id == pos.pk


def test_an_unverified_account_is_never_linked_and_an_erased_pos_customer_is_skipped(settings: Any) -> None:
    settings.SHOP_CODE_RESEND_SECONDS = 0
    Customer.objects.create(phone=CANON, name="Erased", erased_at=timezone.now())
    ask()
    assert ShopCustomer.objects.get().pos_customer_id is None
    body = sign_in()
    assert body["customer"]["in_store_customer"] is None


def test_no_pos_customer_means_no_link() -> None:
    assert sign_in()["customer"]["in_store_customer"] is None


# ---- separation from staff authentication ------------------------------------------------------------------


def test_a_customer_token_opens_no_staff_endpoint(users: dict[str, Any]) -> None:
    token = sign_in()["token"]
    client = authed(token)
    for url in (
        "/api/v1/auth/me/",
        "/api/v1/items/",
        "/api/v1/users/",
        "/api/v1/service-jobs/",
        "/api/v1/dashboard/",
    ):
        assert client.get(url).status_code in (401, 403), url


def test_a_staff_session_opens_no_customer_endpoint(users: dict[str, Any]) -> None:
    staff = client_as(users["sa"])
    for path in ("me/", "me/addresses/", "me/export/"):
        assert staff.get(BASE + path).status_code == 401, path
    assert staff.post(BASE + "auth/logout/", {}, format="json").status_code == 401


def test_a_customer_is_not_a_staff_user() -> None:
    from accounts.models import User

    sign_in()
    assert not User.objects.filter(login_id__icontains="SHC").exists()
    assert ShopCustomer.objects.count() == 1


@pytest.mark.parametrize("header", ["Customer nonsense", "Bearer abc", "Customer", "customer x", ""])
def test_a_bad_token_is_401(header: str) -> None:
    client = APIClient()
    if header:
        client.credentials(HTTP_AUTHORIZATION=header)
    r = client.get(BASE + "me/")
    assert r.status_code == 401 and r["WWW-Authenticate"] == "Customer"


def test_sign_out_revokes_the_session() -> None:
    token = sign_in()["token"]
    client = authed(token)
    assert client.post(BASE + "auth/logout/", {}, format="json").status_code == 204
    assert client.get(BASE + "me/").status_code == 401
    assert ShopSession.objects.get().revoked_at is not None


def test_an_expired_session_is_401() -> None:
    token = sign_in()["token"]
    ShopSession.objects.update(expires_at=timezone.now() - timedelta(seconds=1))
    assert authed(token).get(BASE + "me/").status_code == 401


def test_a_session_lasts_the_configured_days(settings: Any) -> None:
    settings.SHOP_SESSION_DAYS = 7
    body = sign_in()
    session = ShopSession.objects.get()
    assert (
        timedelta(days=6, hours=23) < session.expires_at - session.created_at <= timedelta(days=7, seconds=5)
    )
    assert body["expires_at"]


def test_one_customer_cannot_use_another_customers_token_for_their_data() -> None:
    a = sign_in("0241234567", "Ama")
    b = sign_in("0551112222", "Kofi")
    assert authed(a["token"]).get(BASE + "me/").json()["name"] == "Ama"
    assert authed(b["token"]).get(BASE + "me/").json()["name"] == "Kofi"


# ---- profile ----------------------------------------------------------------------------------------------


def test_profile_read_and_update() -> None:
    client = authed(sign_in()["token"])
    r = client.patch(BASE + "me/", {"name": "  Ama K. Mensah ", "email": "ama@example.com"}, format="json")
    assert (
        r.status_code == 200
        and r.json()["name"] == "Ama K. Mensah"
        and r.json()["email"] == "ama@example.com"
    )
    assert AuditEvent.objects.filter(action="shop_profile_updated").count() == 1


def test_the_phone_cannot_be_changed_through_the_profile() -> None:
    client = authed(sign_in()["token"])
    r = client.patch(BASE + "me/", {"phone": OTHER, "name": "Ama"}, format="json")
    assert r.status_code == 200 and r.json()["phone"] == CANON


@pytest.mark.parametrize(
    "body", [{"name": "   "}, {"name": ""}, {"email": "not-an-email"}, {"name": "x" * 121}]
)
def test_bad_profile_input_is_400(body: dict[str, Any]) -> None:
    client = authed(sign_in()["token"])
    r = client.patch(BASE + "me/", body, format="json")
    assert r.status_code == 400 and r.json()["code"] == "validation_error"


# ---- addresses --------------------------------------------------------------------------------------------

ADDRESS = {"recipient_name": "Ama Mensah", "line1": "12 Ring Road", "city": "Accra"}


def test_addresses_crud_and_the_default_rules() -> None:
    client = authed(sign_in()["token"])
    first = client.post(BASE + "me/addresses/", ADDRESS, format="json")
    assert first.status_code == 201 and first.json()["is_default"] is True  # the first one is the default
    second = client.post(
        BASE + "me/addresses/", {**ADDRESS, "line1": "9 Oxford St", "is_default": True}, format="json"
    )
    assert second.json()["is_default"] is True
    rows = client.get(BASE + "me/addresses/").json()
    assert [r["is_default"] for r in rows] == [True, False] and rows[0]["line1"] == "9 Oxford St"
    # make the first one the default again
    back = client.patch(BASE + f"me/addresses/{first.json()['id']}/", {"is_default": True}, format="json")
    assert back.status_code == 200 and ShopAddress.objects.filter(is_default=True).count() == 1
    # the default cannot be switched off directly
    off = client.patch(BASE + f"me/addresses/{first.json()['id']}/", {"is_default": False}, format="json")
    assert off.status_code == 409 and off.json()["code"] == "default_address"
    # deleting the default promotes the other
    assert client.delete(BASE + f"me/addresses/{first.json()['id']}/").status_code == 204
    assert [r["is_default"] for r in client.get(BASE + "me/addresses/").json()] == [True]


def test_address_input_is_validated() -> None:
    client = authed(sign_in()["token"])
    for bad in (
        {},
        {**ADDRESS, "city": "  "},
        {**ADDRESS, "line1": ""},
        {**ADDRESS, "phone": "123"},
        {**ADDRESS, "recipient_name": "x" * 121},
    ):
        assert client.post(BASE + "me/addresses/", bad, format="json").status_code == 400, bad
    assert not ShopAddress.objects.exists()
    ok = client.post(BASE + "me/addresses/", {**ADDRESS, "phone": "055 111 2222"}, format="json")
    assert ok.status_code == 201 and ok.json()["phone"] == OTHER


def test_at_most_ten_addresses() -> None:
    client = authed(sign_in()["token"])
    for n in range(10):
        assert (
            client.post(BASE + "me/addresses/", {**ADDRESS, "line1": f"{n} Road"}, format="json").status_code
            == 201
        )
    r = client.post(BASE + "me/addresses/", ADDRESS, format="json")
    assert r.status_code == 409 and r.json()["code"] == "address_limit"


def test_an_address_of_another_customer_is_404() -> None:
    a = authed(sign_in("0241234567", "Ama")["token"])
    b = authed(sign_in("0551112222", "Kofi")["token"])
    mine = a.post(BASE + "me/addresses/", ADDRESS, format="json").json()
    assert b.get(BASE + "me/addresses/").json() == []
    assert b.patch(BASE + f"me/addresses/{mine['id']}/", {"city": "Kumasi"}, format="json").status_code == 404
    assert b.delete(BASE + f"me/addresses/{mine['id']}/").status_code == 404
    assert ShopAddress.objects.get().city == "Accra"


# ---- export and deletion ----------------------------------------------------------------------------------


def test_the_export_holds_everything_about_this_customer_only() -> None:
    a = authed(sign_in("0241234567", "Ama")["token"])
    b = authed(sign_in("0551112222", "Kofi")["token"])
    a.post(BASE + "me/addresses/", ADDRESS, format="json")
    b.post(BASE + "me/addresses/", {**ADDRESS, "line1": "Secret Lane"}, format="json")
    data = a.get(BASE + "me/export/").json()
    assert data["phone"] == CANON and data["name"] == "Ama" and len(data["addresses"]) == 1
    assert "Secret Lane" not in str(data) and "+233551112222" not in str(data)
    assert AuditEvent.objects.filter(action="shop_account_exported").count() == 1


def test_deleting_an_account_removes_the_personal_details_and_ends_every_session() -> None:
    pos = Customer.objects.create(phone=CANON, name="Ama in store")
    body = sign_in()
    client = authed(body["token"])
    client.post(BASE + "me/addresses/", ADDRESS, format="json")
    assert client.post(BASE + "me/delete/", {"confirm": "nope"}, format="json").status_code == 400
    assert ShopCustomer.objects.get().deleted_at is None
    assert client.post(BASE + "me/delete/", {"confirm": "DELETE"}, format="json").status_code == 204
    row = ShopCustomer.objects.get()
    assert row.deleted_at is not None and row.name == "Deleted customer" and row.email == ""
    assert row.phone != CANON and row.phone.startswith("+999") and row.pos_customer_id is None
    assert not ShopAddress.objects.exists() and not ShopCode.objects.exists()
    assert client.get(BASE + "me/").status_code == 401
    pos.refresh_from_db()
    assert pos.name == "Ama in store"  # the in-store record follows its own retention


def test_after_deletion_the_number_can_sign_up_again_as_a_new_account() -> None:
    first = sign_in()
    authed(first["token"]).post(BASE + "me/delete/", {"confirm": "DELETE"}, format="json")
    FakeSmsAdapter.outbox.clear()
    second = sign_in(name="Ama Again")
    assert second["customer"]["reference"] != first["customer"]["reference"]
    assert ShopCustomer.objects.filter(deleted_at__isnull=True).count() == 1


def test_a_deleted_account_cannot_be_reached_with_its_old_phone_or_token() -> None:
    first = sign_in()
    authed(first["token"]).post(BASE + "me/delete/", {"confirm": "DELETE"}, format="json")
    r = post(APIClient(), "auth/verify-code/", {"phone": PHONE, "code": "123456"})
    assert r.status_code == 400 and r.json()["code"] == "invalid_code"


# ---- audit ------------------------------------------------------------------------------------------------


def test_audit_rows_name_the_customer_by_reference_and_never_carry_personal_values() -> None:
    body = sign_in("024 123 4567", "Ama Mensah")
    client = authed(body["token"])
    client.patch(BASE + "me/", {"name": "Ama M", "email": "ama@example.com"}, format="json")
    client.get(BASE + "me/export/")
    client.post(BASE + "me/delete/", {"confirm": "DELETE"}, format="json")
    actions = set(AuditEvent.objects.filter(actor_role="shop_customer").values_list("action", flat=True))
    assert {
        "shop_account_created",
        "shop_code_requested",
        "shop_account_verified",
        "shop_profile_updated",
        "shop_account_exported",
        "shop_account_deleted",
    } <= actions
    for event in AuditEvent.objects.filter(actor_role="shop_customer"):
        text = f"{event.before_values}{event.after_values}{event.actor_login_id}"
        for secret in ("Ama", "ama@example.com", "233241234567", "0241234567", body["token"]):
            assert secret not in text, (event.action, secret)
        assert event.target_ref.startswith("SHC-")


def test_a_failed_guess_is_audited() -> None:
    ask()
    post(APIClient(), "auth/verify-code/", {"phone": PHONE, "code": "000000"})
    assert AuditEvent.objects.filter(action="shop_code_failed").exists()


# ---- purge of unverified accounts -------------------------------------------------------------------------


def test_unverified_accounts_older_than_thirty_days_are_purged() -> None:
    old = ShopCustomer.objects.create(phone="+233241110001")
    recent = ShopCustomer.objects.create(phone="+233241110002")
    verified_old = ShopCustomer.objects.create(phone="+233241110003", phone_verified_at=timezone.now())
    ShopCode.objects.create(customer=old, code_hash="x", expires_at=timezone.now())
    ShopCustomer.objects.filter(pk__in=[old.pk, verified_old.pk]).update(
        created_at=timezone.now() - timedelta(days=31)
    )
    out = StringIO()
    call_command("purge_unverified_shop_accounts", "--dry-run", stdout=out)
    assert "would delete 1" in out.getvalue() and ShopCustomer.objects.count() == 3
    call_command("purge_unverified_shop_accounts", stdout=out)
    assert set(ShopCustomer.objects.values_list("pk", flat=True)) == {recent.pk, verified_old.pk}
    assert not ShopCode.objects.exists()
    event = AuditEvent.objects.get(action="shop_unverified_purged")
    assert event.after_values == {"count": 1, "days": 30}


def test_the_purge_period_is_a_setting_and_a_flag() -> None:
    row = ShopCustomer.objects.create(phone="+233241110004")
    ShopCustomer.objects.update(created_at=timezone.now() - timedelta(days=10))
    call_command("purge_unverified_shop_accounts", "--days", "30", stdout=StringIO())
    assert ShopCustomer.objects.filter(pk=row.pk).exists()
    call_command("purge_unverified_shop_accounts", "--days", "5", stdout=StringIO())
    assert not ShopCustomer.objects.exists()
    with pytest.raises(SystemExit):
        call_command("purge_unverified_shop_accounts", "--days", "0", stdout=StringIO(), stderr=StringIO())


def test_an_account_that_verifies_in_time_survives_the_purge() -> None:
    sign_in()
    ShopCustomer.objects.update(created_at=timezone.now() - timedelta(days=90))
    call_command("purge_unverified_shop_accounts", stdout=StringIO())
    assert ShopCustomer.objects.count() == 1


# ---- concurrency ------------------------------------------------------------------------------------------


@pytest.mark.django_db(transaction=True)
def test_a_code_entered_twice_at_once_signs_in_exactly_once() -> None:
    ask()
    code = last_code()
    barrier = threading.Barrier(2)

    def run(_: int) -> int:
        try:
            barrier.wait(timeout=10)
            return int(
                post(
                    APIClient(), "auth/verify-code/", {"phone": PHONE, "code": code, "name": "A"}
                ).status_code
            )
        finally:
            connection.close()

    with ThreadPoolExecutor(2) as pool:
        results = sorted(pool.map(run, [1, 2]))
    assert results == [200, 400]
    assert ShopSession.objects.count() == 1


@pytest.mark.django_db(transaction=True)
def test_two_first_requests_for_one_new_phone_make_one_account(settings: Any) -> None:
    settings.SHOP_CODE_RESEND_SECONDS = 0
    barrier = threading.Barrier(2)

    def run(_: int) -> int:
        try:
            barrier.wait(timeout=10)
            return int(ask().status_code)
        finally:
            connection.close()

    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(run, [1, 2]))
    assert results == [202, 202]
    assert ShopCustomer.objects.filter(phone=CANON).count() == 1


@pytest.mark.django_db(transaction=True)
def test_two_guess_storms_cannot_beat_the_attempt_limit() -> None:
    ask()
    code = last_code()
    wrong = "000000" if code != "000000" else "111111"
    barrier = threading.Barrier(4)

    def run(_: int) -> int:
        try:
            barrier.wait(timeout=10)
            return int(post(APIClient(), "auth/verify-code/", {"phone": PHONE, "code": wrong}).status_code)
        finally:
            connection.close()

    with ThreadPoolExecutor(4) as pool:
        assert set(pool.map(run, range(4))) == {400}
    assert ShopCode.objects.get().attempts == 4

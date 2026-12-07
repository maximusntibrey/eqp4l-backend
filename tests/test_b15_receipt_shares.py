# mypy: disable-error-code="index, union-attr, arg-type"
# ruff: noqa: F811  (fixtures imported from another test module)
"""B15.2 (CR5b) share by e-mail and secure link; O3.14/O3.15 backend parts; X15.2 public link abuse."""

import hashlib
import json
import uuid
from datetime import timedelta
from typing import Any

import pytest
from django.core import mail
from django.core.cache import cache
from django.utils import timezone
from rest_framework.test import APIClient

from audit.models import AuditEvent
from notifications.models import Notification
from sales.models import ReceiptShare
from tests.api import call, client_as
from tests.test_b14_price_audit import at_branch
from tests.test_b14_receipt_pdf import item, sold  # noqa: F401 (fixtures)

SHARES = "/api/v1/receipts/{}/shares/"
PUBLIC = "/api/v1/public/receipts/{}/"
PDF = "/api/v1/public/receipts/{}/pdf/"
BAD = "A" * 22


@pytest.fixture(autouse=True)
def _clean(settings: Any) -> None:
    cache.clear()
    settings.PDF_COMPRESSION = False
    settings.THROTTLE_RATES = {**settings.THROTTLE_RATES, "public": "1000/min", "public_miss": "5/min"}


def share(client: Any, number: str, **body: Any) -> Any:
    return call(client, "POST", SHARES.format(number), {"channel": "link", **body})


def test_a_link_share_returns_the_secret_once_and_stores_only_its_hash(sold: dict[str, Any]) -> None:
    response = share(sold["ba"], sold["number"])
    assert response.status_code == 201
    body = response.json()
    token = body["token"]
    assert len(token) == 22 and token in body["link"] and body["status"] == "active"
    row = ReceiptShare.objects.get()
    assert row.token_hash == hashlib.sha256(token.encode()).hexdigest() and token not in row.token_hash
    listed = sold["ba"].get(SHARES.format(sold["number"])).json()
    assert len(listed) == 1 and "token" not in listed[0] and "token_hash" not in listed[0]
    assert token not in json.dumps(listed)


def test_a_retry_with_the_same_key_gives_the_same_link_and_one_share(sold: dict[str, Any]) -> None:
    key = uuid.uuid4()
    first = call(sold["ba"], "POST", SHARES.format(sold["number"]), {"channel": "link"}, key=key)
    again = call(sold["ba"], "POST", SHARES.format(sold["number"]), {"channel": "link"}, key=key)
    assert first.json()["token"] == again.json()["token"] and ReceiptShare.objects.count() == 1
    other = share(sold["ba"], sold["number"]).json()
    assert other["token"] != first.json()["token"]


def test_the_public_view_shows_the_receipt_without_contact_details_minimum_or_discount(
    sold: dict[str, Any],
) -> None:
    token = share(sold["ba"], sold["number"]).json()["token"]
    response = APIClient().get(PUBLIC.format(token))
    assert response.status_code == 200
    data = response.json()
    assert data["number"] == sold["number"] and data["snapshot"]["customer"] == {"name": "Ama Mensah"}
    assert data["snapshot"]["staff_name"]
    text = json.dumps(data).lower()
    for word in (
        "0244123456",
        "phone",
        "email",
        "80.00",
        "100.00",
        "discount",
        "minimum",
        "min_price",
        "cost",
    ):
        assert word not in text, word
    assert ReceiptShare.objects.get().view_count == 1


def test_public_responses_carry_the_protective_headers(sold: dict[str, Any]) -> None:
    token = share(sold["ba"], sold["number"]).json()["token"]
    for url in (PUBLIC.format(token), PDF.format(token), PUBLIC.format(BAD)):
        response = APIClient().get(url)
        assert response["X-Robots-Tag"].startswith("noindex")
        assert response["Cache-Control"] == "no-store" and response["Referrer-Policy"] == "no-referrer"
        assert "frame-ancestors 'none'" in response["Content-Security-Policy"]
        assert response["X-Content-Type-Options"] == "nosniff"


def test_the_public_pdf_has_the_content_but_not_the_phone_number(sold: dict[str, Any]) -> None:
    token = share(sold["ba"], sold["number"]).json()["token"]
    response = APIClient().get(PDF.format(token))
    assert response.status_code == 200 and response["Content-Type"] == "application/pdf"
    assert sold["number"].encode() in response.content and b"0244123456" not in response.content
    assert b"+233244123456" not in response.content


def test_expired_revoked_unknown_and_malformed_tokens_are_the_same_404(
    sold: dict[str, Any], settings: Any
) -> None:
    settings.THROTTLE_RATES = {**settings.THROTTLE_RATES, "public_miss": "100/min"}
    live = share(sold["ba"], sold["number"]).json()
    expired = share(sold["ba"], sold["number"]).json()
    revoked = share(sold["ba"], sold["number"]).json()
    past = timezone.now() - timedelta(days=4)
    ReceiptShare.objects.filter(pk=expired["id"]).update(
        created_at=past, expires_at=past + timedelta(hours=72)
    )
    done = call(sold["ba"], "POST", SHARES.format(sold["number"]) + f"{revoked['id']}/revoke/")
    assert done.status_code == 200 and done.json()["status"] == "revoked"
    assert APIClient().get(PUBLIC.format(live["token"])).status_code == 200
    answers = [
        APIClient().get(PUBLIC.format(t))
        for t in (expired["token"], revoked["token"], BAD, "short", "x" * 300, "a.b-c")
    ]
    assert {a.status_code for a in answers} == {404}
    assert len({json.dumps(a.json()) for a in answers}) == 1
    assert APIClient().get(PDF.format(revoked["token"])).status_code == 404


def test_guessing_tokens_is_stopped_after_a_few_misses(sold: dict[str, Any]) -> None:
    live = share(sold["ba"], sold["number"]).json()["token"]
    codes = [APIClient().get(PUBLIC.format(f"{i:022d}")).status_code for i in range(8)]
    assert codes[:5] == [404] * 5 and codes[5:] == [429] * 3
    assert APIClient().get(PUBLIC.format(live)).status_code == 429  # the guesser's address is blocked for now
    assert APIClient(REMOTE_ADDR="10.9.9.9").get(PUBLIC.format(live)).status_code == 200  # others are not


def test_valid_views_do_not_use_up_the_miss_budget(sold: dict[str, Any]) -> None:
    live = share(sold["ba"], sold["number"]).json()["token"]
    assert all(APIClient().get(PUBLIC.format(live)).status_code == 200 for _ in range(20))


def test_the_general_public_throttle_also_applies(sold: dict[str, Any], settings: Any) -> None:
    settings.THROTTLE_RATES = {**settings.THROTTLE_RATES, "public": "3/min"}
    live = share(sold["ba"], sold["number"]).json()["token"]
    codes = [APIClient().get(PUBLIC.format(live)).status_code for _ in range(5)]
    assert codes == [200, 200, 200, 429, 429]


def test_a_link_longer_than_the_maximum_is_refused_and_the_default_is_three_days(
    sold: dict[str, Any],
) -> None:
    refused = share(sold["ba"], sold["number"], expires_in_hours=24 * 31)
    assert refused.status_code == 400 and refused.json()["errors"][0]["field"] == "expires_in_hours"
    assert share(sold["ba"], sold["number"], expires_in_hours=0).status_code == 400
    row = share(sold["ba"], sold["number"]).json()
    span = ReceiptShare.objects.get(pk=row["id"])
    assert (span.expires_at - span.created_at).total_seconds() == 72 * 3600


def test_email_share_sends_the_link_and_stores_no_address(sold: dict[str, Any]) -> None:
    response = share(sold["ba"], sold["number"], channel="email", email="buyer@example.com")
    assert response.status_code == 201 and response.json()["email_status"] == "sent"
    assert len(mail.outbox) == 1 and mail.outbox[0].to == ["buyer@example.com"]
    token = response.json()["token"]
    assert token in mail.outbox[0].body and sold["number"] in mail.outbox[0].subject
    assert "80.00" not in mail.outbox[0].body and "minimum" not in mail.outbox[0].body.lower()
    stored = json.dumps(list(ReceiptShare.objects.values()), default=str) + json.dumps(
        list(AuditEvent.objects.values_list("before_values", "after_values")), default=str
    )
    assert "buyer@example.com" not in stored and token not in stored


def test_a_replayed_email_share_does_not_send_twice(sold: dict[str, Any]) -> None:
    key = uuid.uuid4()
    body = {"channel": "email", "email": "buyer@example.com"}
    call(sold["ba"], "POST", SHARES.format(sold["number"]), body, key=key)
    call(sold["ba"], "POST", SHARES.format(sold["number"]), body, key=key)
    assert len(mail.outbox) == 1


@pytest.mark.parametrize("address", ["", "nope", "a@b", "x y@z.com"])
def test_email_share_needs_a_valid_address(address: str, sold: dict[str, Any]) -> None:
    response = share(sold["ba"], sold["number"], channel="email", email=address)
    assert response.status_code == 400 and response.json()["errors"][0]["field"] == "email"
    assert not ReceiptShare.objects.exists() and not mail.outbox


def test_email_failure_is_a_failed_state_with_a_notification_and_the_link_still_works(
    sold: dict[str, Any], users: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(*args: Any, **kwargs: Any) -> int:
        raise OSError("smtp down")

    monkeypatch.setattr("sales.sharing.send_mail", boom)
    response = share(sold["ba"], sold["number"], channel="email", email="buyer@example.com")
    assert response.status_code == 201 and response.json()["email_status"] == "failed"
    note = Notification.objects.get(type="receipt_email_failed")
    assert note.recipient_id == users["ba"].pk and "buyer@example.com" not in json.dumps(note.payload)
    assert APIClient().get(PUBLIC.format(response.json()["token"])).status_code == 200


def test_without_a_provider_the_email_channel_says_not_configured(
    sold: dict[str, Any], settings: Any
) -> None:
    settings.EMAIL_CONFIGURED = False
    response = share(sold["ba"], sold["number"], channel="email", email="buyer@example.com")
    assert response.status_code == 201 and response.json()["email_status"] == "not_configured"
    assert not mail.outbox


def test_each_share_and_revoke_is_audited_without_the_token(
    sold: dict[str, Any], users: dict[str, Any]
) -> None:
    created = share(sold["ba"], sold["number"]).json()
    call(sold["ba"], "POST", SHARES.format(sold["number"]) + f"{created['id']}/revoke/")
    shared = AuditEvent.objects.get(action="receipt_shared")
    revoked = AuditEvent.objects.get(action="receipt_share_revoked")
    assert shared.actor_id == revoked.actor_id == users["ba"].pk and shared.target_ref == sold["number"]
    assert shared.after_values["channel"] == "link" and created["token"] not in json.dumps(
        shared.after_values
    )


@pytest.mark.parametrize("who", ["sa", "ba", "fs"])
def test_who_may_share_a_receipt_of_the_own_branch(
    who: str, users: dict[str, Any], locations: dict[str, Any], sold: dict[str, Any]
) -> None:
    client = at_branch(users, who, locations["a"])
    assert share(client, sold["number"]).status_code == 201
    assert client.get(SHARES.format(sold["number"])).status_code == 200


@pytest.mark.parametrize("who", ["wa", "cw"])
def test_warehouse_roles_cannot_share_or_list(who: str, users: dict[str, Any], sold: dict[str, Any]) -> None:
    client = client_as(users[who])
    assert share(client, sold["number"]).status_code == 403
    assert client.get(SHARES.format(sold["number"])).status_code == 403


def test_another_branch_cannot_share_list_or_revoke(
    users: dict[str, Any], locations: dict[str, Any], sold: dict[str, Any], make_user: Any
) -> None:
    created = share(sold["ba"], sold["number"]).json()
    other_ba = client_as(make_user("branch_admin", "b"))
    fs_at_b = at_branch(users, "fs", locations["b"])
    missing = share(other_ba, "RCP-999999")
    for client in (other_ba, fs_at_b):
        assert share(client, sold["number"]).json() == missing.json()
        assert client.get(SHARES.format(sold["number"])).status_code == 404
        revoke = call(client, "POST", SHARES.format(sold["number"]) + f"{created['id']}/revoke/")
        assert revoke.status_code == 404
    assert APIClient().get(PUBLIC.format(created["token"])).status_code == 200  # still live


def test_anonymous_cannot_share(sold: dict[str, Any]) -> None:
    assert APIClient().post(
        SHARES.format(sold["number"]), {"channel": "link"}, format="json"
    ).status_code in (401, 403)


def test_a_credit_note_can_be_shared_too(sold: dict[str, Any]) -> None:
    cancelled = call(
        sold["ba"], "POST", f"/api/v1/sales/{sold['sale']['id']}/cancel/", {"reason": "Customer returned it"}
    )
    note = cancelled.json()["credit_note_number"]
    token = share(sold["ba"], note).json()["token"]
    data = APIClient().get(PUBLIC.format(token)).json()
    assert data["kind"] == "credit_note" and data["snapshot"]["original_receipt"] == sold["number"]


def test_revoking_twice_is_harmless_and_a_missing_share_is_404(sold: dict[str, Any]) -> None:
    created = share(sold["ba"], sold["number"]).json()
    url = SHARES.format(sold["number"]) + f"{created['id']}/revoke/"
    assert call(sold["ba"], "POST", url).status_code == 200
    assert call(sold["ba"], "POST", url).json()["status"] == "revoked"
    assert call(sold["ba"], "POST", SHARES.format(sold["number"]) + "99999/revoke/").status_code == 404
    assert AuditEvent.objects.filter(action="receipt_share_revoked").count() == 1

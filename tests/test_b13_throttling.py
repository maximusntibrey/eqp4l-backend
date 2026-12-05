"""B13.3: rate limits (429 + Retry-After) on login, writes and public routes.

Also the client IP behind a proxy.

The limits are small here on purpose (conftest gives every other test a huge allowance).
"""

from typing import Any

import pytest
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.test import APIClient, APIRequestFactory
from rest_framework.views import APIView

from accounts.models import LoginLog
from audit.models import AuditEvent
from audit.services import record_event
from branches.models import Location
from config.clientip import client_ip
from config.throttling import PublicRateThrottle
from tests.api import call, client_as
from tests.conftest import PASSWORD

pytestmark = pytest.mark.django_db
LOGIN = "/api/v1/auth/login/"


def attempt(client: APIClient, login_id: str, password: str = "wrong-password-123", **extra: Any) -> Any:  # noqa: S107
    token = client.get("/api/v1/auth/csrf/").json()["csrf_token"]
    return client.post(
        LOGIN, {"login_id": login_id, "password": password}, format="json", HTTP_X_CSRFTOKEN=token, **extra
    )


def request_with(**meta: str) -> Any:
    return APIRequestFactory().get("/", **meta)  # type: ignore[arg-type]


# ---- the client IP behind a proxy ------------------------------------------------------------------------


def test_without_a_proxy_the_forwarded_header_is_ignored(settings: Any) -> None:
    settings.NUM_PROXIES = 0
    assert client_ip(request_with(REMOTE_ADDR="10.0.0.9", HTTP_X_FORWARDED_FOR="1.2.3.4")) == "10.0.0.9"


@pytest.mark.parametrize(
    ("proxies", "forwarded", "expected"),
    [
        (1, "5.6.7.8", "5.6.7.8"),
        (1, "9.9.9.9, 5.6.7.8", "5.6.7.8"),  # a client-chosen first entry cannot win
        (2, "9.9.9.9, 5.6.7.8, 10.1.1.1", "5.6.7.8"),
        (3, "5.6.7.8", "5.6.7.8"),  # fewer entries than proxies: the first one
        (1, "", "10.0.0.9"),  # no header: the connection address
    ],
)
def test_behind_a_proxy_the_address_is_the_one_the_trusted_proxy_appended(
    proxies: int, forwarded: str, expected: str, settings: Any
) -> None:
    settings.NUM_PROXIES = proxies
    meta = {"REMOTE_ADDR": "10.0.0.9"}
    if forwarded:
        meta["HTTP_X_FORWARDED_FOR"] = forwarded
    assert client_ip(request_with(**meta)) == expected


def test_no_request_means_no_address() -> None:
    assert client_ip(None) is None


def test_the_audit_trail_and_the_login_log_record_the_real_client(
    settings: Any, users: dict[str, Any]
) -> None:
    settings.NUM_PROXIES = 1
    behind = "198.51.100.1, 203.0.113.7"
    response = attempt(APIClient(), users["sa"].login_id, PASSWORD, HTTP_X_FORWARDED_FOR=behind)
    assert response.status_code == 200
    assert LoginLog.objects.filter(ip="203.0.113.7").exists()
    record = request_with(REMOTE_ADDR="10.0.0.9", HTTP_X_FORWARDED_FOR=behind)
    assert record_event("probe", request=record).ip == "203.0.113.7"
    assert AuditEvent.objects.filter(action="probe", ip="203.0.113.7").count() == 1


def test_a_lockout_follows_the_real_client_not_the_proxy(settings: Any, users: dict[str, Any]) -> None:
    """Failed logins from one client address lock that address, not everyone behind the same proxy."""
    settings.NUM_PROXIES = 1
    attacker, other = "203.0.113.50", "203.0.113.51"
    locked = False
    for _ in range(12):
        response = attempt(APIClient(), users["ba"].login_id, HTTP_X_FORWARDED_FOR=attacker)
        locked = locked or response.status_code == 429
    assert locked  # the existing lockout fires for the attacker's address
    ok = attempt(APIClient(), users["ba"].login_id, PASSWORD, HTTP_X_FORWARDED_FOR=other)
    assert ok.status_code == 200, ok.content  # another client behind the same proxy is not locked out


# ---- throttles -------------------------------------------------------------------------------------------


def test_login_is_limited_per_client_address_with_retry_after(settings: Any) -> None:
    settings.THROTTLE_RATES = {**settings.THROTTLE_RATES, "auth": "3/min"}
    statuses = [attempt(APIClient(), "NOBODY-1").status_code for _ in range(3)]
    assert 429 not in statuses
    blocked = attempt(APIClient(), "NOBODY-1")
    assert blocked.status_code == 429 and blocked.json()["code"] == "rate_limited"
    assert int(blocked["Retry-After"]) >= 1
    settings.NUM_PROXIES = 1  # another address has its own counter
    assert attempt(APIClient(), "NOBODY-1", HTTP_X_FORWARDED_FOR="192.0.2.77").status_code != 429


def test_password_change_is_limited_too(settings: Any, users: dict[str, Any]) -> None:
    settings.THROTTLE_RATES = {**settings.THROTTLE_RATES, "auth": "3/min"}
    client = client_as(users["ba"])  # the login already counted once for this address
    body = {"current_password": "not-the-password", "new_password": "Another-long-pass-9"}
    codes = [call(client, "POST", "/api/v1/auth/password/", body).status_code for _ in range(4)]
    assert 429 in codes[2:] and 429 not in codes[:2]


def test_writes_are_limited_per_user_and_reads_are_not(
    settings: Any, users: dict[str, Any], locations: dict[str, Any]
) -> None:
    settings.THROTTLE_RATES = {**settings.THROTTLE_RATES, "writes": "3/min"}
    ba, sa = client_as(users["fs"]), client_as(users["sa"])  # both may choose a working branch
    choose = {"branch_id": locations["a"].pk}
    codes = [call(ba, "PUT", "/api/v1/working-branch/", choose).status_code for _ in range(3)]
    assert 429 not in codes
    blocked = call(ba, "PUT", "/api/v1/working-branch/", choose)
    assert (
        blocked.status_code == 429 and blocked.json()["code"] == "rate_limited" and "Retry-After" in blocked
    )
    assert all(call(ba, "GET", "/api/v1/branches/").status_code == 200 for _ in range(10))  # reads are free
    assert call(sa, "PUT", "/api/v1/working-branch/", choose).status_code != 429  # another user


def test_a_throttled_write_changes_nothing(settings: Any, users: dict[str, Any]) -> None:
    settings.THROTTLE_RATES = {**settings.THROTTLE_RATES, "writes": "1/min"}
    sa = client_as(users["sa"])
    first = call(sa, "POST", "/api/v1/branches/", {"code": "N1", "name": "New 1", "branch_type": "branch"})
    assert first.status_code == 201
    blocked = call(sa, "POST", "/api/v1/branches/", {"code": "N2", "name": "New 2", "branch_type": "branch"})
    assert blocked.status_code == 429
    assert not Location.objects.filter(code="N2").exists()


def test_the_public_throttle_limits_a_route_with_no_login_per_address(settings: Any) -> None:
    settings.THROTTLE_RATES = {**settings.THROTTLE_RATES, "public": "2/min"}

    class Probe(APIView):
        authentication_classes: list[Any] = []  # noqa: RUF012
        permission_classes = [AllowAny]  # noqa: RUF012
        throttle_classes = [PublicRateThrottle]  # noqa: RUF012

        def get(self, request: Any) -> Response:
            return Response({"ok": True})

    factory, view = APIRequestFactory(), Probe.as_view()
    answers = [view(factory.get("/p", REMOTE_ADDR="198.51.100.9")).status_code for _ in range(3)]
    assert answers == [200, 200, 429]
    assert view(factory.get("/p", REMOTE_ADDR="198.51.100.10")).status_code == 200
    assert "Retry-After" in view(factory.get("/p", REMOTE_ADDR="198.51.100.9"))


def test_a_missing_rate_means_no_limit(settings: Any) -> None:
    settings.THROTTLE_RATES = {"auth": None, "writes": None, "public": None}
    assert all(attempt(APIClient(), "NOBODY-2").status_code != 429 for _ in range(5))

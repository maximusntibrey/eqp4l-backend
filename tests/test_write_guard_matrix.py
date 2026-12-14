# ruff: noqa: F811 (the `w` fixture is imported by name and used as an argument)
"""X12.1: coverage matrix over EVERY write operation in the published contract.

Per write operation, three columns, all with the real CSRF check on (the default test client skips it):
  1. a logged-in caller who leaves out the X-CSRFToken header gets 403 and nothing is written;
  2. with the token but without a valid Idempotency-Key the answer is 400 (the three login/logout/password
     operations are the documented exceptions and need no key);
  3. with the token and a fresh key the operation works (2xx), so the two refusals above are not accidents.
The matrix is built from the contract file itself, so a new write operation that is not in the test world
fails `test_the_matrix_covers_every_write_in_the_contract` until it is added.
"""

import uuid
from typing import Any

import pytest
from rest_framework.test import APIClient

from audit.models import AuditEvent
from stock_ledger.models import StockMovement
from tests.test_api_matrix import (  # noqa: F401 (fixtures are used by name)
    FS,
    NO_KEY,
    OPS,
    ROLES,
    SA,
    SPEC,
    WRITE,
    _media,
    w,
)

WRITE_METHODS = {m.upper() for m in WRITE}
LOGIN = ("POST", "/api/v1/auth/login/")
SESSION_WRITES = [
    (op, spec) for op, spec in OPS.items() if op[0] in WRITE_METHODS and op != LOGIN
]  # login has no session yet: its own test below
ID = [f"{m} {p}" for (m, p), _ in SESSION_WRITES]
CSRF_HEADER = "HTTP_X_CSRFTOKEN"


def csrf(token: str) -> dict[str, Any]:
    """The extra request arguments that carry a CSRF token."""
    return {CSRF_HEADER: token}


def enforcing_client(role: str, w: dict[str, Any]) -> tuple[APIClient, str]:
    """A logged-in client whose requests are CSRF-checked, and the current CSRF token."""
    client = APIClient(enforce_csrf_checks=True)
    token = client.get("/api/v1/auth/csrf/").json()["csrf_token"]
    user = w["users"][role]
    from tests.conftest import PASSWORD

    ok = client.post(
        "/api/v1/auth/login/",
        {"login_id": user.login_id, "password": PASSWORD},
        format="json",
        **csrf(token),
    )
    assert ok.status_code == 200, ok.content
    token = client.cookies["csrftoken"].value
    if role in (SA, FS):  # same working-branch setup as the permission matrix
        picked = client.put(
            "/api/v1/working-branch/",
            {"branch_id": w["a"].pk},
            format="json",
            HTTP_IDEMPOTENCY_KEY=str(uuid.uuid4()),
            **csrf(token),
        )
        assert picked.status_code == 200, picked.content
    return client, token


def call(client: APIClient, method: str, built: tuple[str, Any, str], *, token: str | None, key: Any) -> Any:
    url, payload, fmt = built
    extra: dict[str, str] = {}
    if token is not None:
        extra[CSRF_HEADER] = token
    if key is True:
        extra["HTTP_IDEMPOTENCY_KEY"] = str(uuid.uuid4())
    elif isinstance(key, str):
        extra["HTTP_IDEMPOTENCY_KEY"] = key
    return getattr(client, method.lower())(url, payload, format=fmt, **extra)


def test_the_matrix_covers_every_write_in_the_contract() -> None:
    in_contract = {
        (m.upper(), p)
        for p, item in SPEC["paths"].items()
        if not p.startswith("/api/v1/shop/")  # customer operations: tests/test_bst2_shop_matrix.py
        for m in item
        if m in WRITE
    }
    assert in_contract == {op for op, _ in SESSION_WRITES} | {LOGIN}
    assert in_contract >= NO_KEY  # the exceptions are real operations


@pytest.mark.parametrize(("op", "spec"), SESSION_WRITES, ids=ID)
def test_every_write_is_refused_without_the_csrf_token_and_changes_nothing(
    op: tuple[str, str], spec: Any, w: dict[str, Any]
) -> None:
    allowed, build = spec
    role = sorted(allowed)[0]
    client, _token = enforcing_client(role, w)
    request = build(w, role)  # a builder may set up records (and their audit rows) first
    audit, ledger = AuditEvent.objects.count(), StockMovement.objects.count()
    response = call(client, op[0], request, token=None, key=True)
    assert response.status_code == 403, (op, response.status_code, response.content)
    assert (AuditEvent.objects.count(), StockMovement.objects.count()) == (audit, ledger)


@pytest.mark.parametrize(("op", "spec"), SESSION_WRITES, ids=ID)
def test_every_write_checks_the_idempotency_key_after_the_csrf_check(
    op: tuple[str, str], spec: Any, w: dict[str, Any]
) -> None:
    allowed, build = spec
    role = sorted(allowed)[0]
    client, token = enforcing_client(role, w)
    if op not in NO_KEY:
        for key in (None, "not-a-uuid", ""):
            response = call(client, op[0], build(w, role), token=token, key=key)
            assert response.status_code == 400, (op, key, response.status_code, response.content)
    done = call(client, op[0], build(w, role), token=token, key=True)
    assert 200 <= done.status_code < 300, (op, done.status_code, done.content)


def test_login_is_refused_without_the_csrf_token_and_works_with_it(w: dict[str, Any]) -> None:
    from tests.conftest import PASSWORD

    user = w["users"]["ba"]
    body = {"login_id": user.login_id, "password": PASSWORD}
    client = APIClient(enforce_csrf_checks=True)
    client.get("/api/v1/auth/csrf/")
    refused = client.post("/api/v1/auth/login/", body, format="json")
    assert refused.status_code == 403, refused.content
    assert client.get("/api/v1/auth/me/").status_code in (401, 403)  # still anonymous
    token = client.cookies["csrftoken"].value
    assert client.post("/api/v1/auth/login/", body, format="json", **csrf(token)).status_code == 200


def test_a_wrong_csrf_token_is_refused_like_a_missing_one(w: dict[str, Any]) -> None:
    client, _token = enforcing_client("wa", w)
    response = client.post(
        "/api/v1/categories/",
        {"internal_key": "forged", "name": "Forged"},
        format="json",
        HTTP_IDEMPOTENCY_KEY=str(uuid.uuid4()),
        **csrf("x" * 64),
    )
    assert response.status_code == 403


def test_the_documented_no_key_operations_are_exactly_the_three_auth_writes() -> None:
    assert {
        ("POST", "/api/v1/auth/login/"),
        ("POST", "/api/v1/auth/logout/"),
        ("POST", "/api/v1/auth/password/"),
    } == NO_KEY
    assert set(ROLES) == {"sa", "wa", "ba", "fs", "cw"}

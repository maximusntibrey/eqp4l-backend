"""B20.1: regression tests for the Sprint 4 release (v1.2.0), run against everything built since.

These are the checks that must stay true across the release: the Sprint 3 sale and receipt flow, the Sprint 4
branch adjustment and reversal flow, one consistent stock ledger, an unchanged contract and hash, additive
migrations only, and the newer modules (services payments, store accounts and carts) never moving stock on
their own. No tag is made here; tagging is the owner's go-ahead (tasks.md B20.1, O4.6)."""

import importlib
import re
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
import yaml
from django.core.management import call_command
from django.db.models import Sum
from rest_framework.test import APIClient

from audit.models import AuditEvent
from inventory.models import Item, ItemPrice, ItemStatus, StockBalance
from sales.models import Sale
from stock_ledger.models import StockMovement
from tests import factories
from tests.api import call, client_as
from tests.test_b6_sales import stock
from tests.test_b14_price_audit import at_branch, sell
from tests.test_b16_branch_adjustments import decide, file, line

pytestmark = pytest.mark.django_db
ROOT = Path(__file__).resolve().parent.parent
CONTRACT = ROOT / "docs" / "api" / "openapi.yaml"
METHODS = ("get", "post", "put", "patch", "delete")


@pytest.fixture
def laptop(locations: dict[str, Any]) -> Item:
    item = Item.objects.create(
        sku="REG-1",
        name="Regression laptop",
        category=factories.category("Laptop"),
        status=ItemStatus.ACTIVE,
        show_on_website=True,
    )
    ItemPrice.objects.create(item=item, min_price=Decimal("80.00"), max_price=Decimal("100.00"))
    stock(locations["a"], item, 10)
    return item


def on_hand(location: Any, item: Item) -> int:
    row = StockBalance.objects.filter(location=location, item=item).first()
    return row.on_hand if row else 0


# ---- the contract and its release hygiene ---------------------------------------------------------


def test_the_contract_version_is_the_same_everywhere() -> None:
    from django.conf import settings

    spec = yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))
    version = spec["info"]["version"]
    assert settings.SPECTACULAR_SETTINGS["VERSION"] == version
    readme = (ROOT / "docs" / "api" / "README.md").read_text(encoding="utf-8")
    assert re.search(rf"^### {re.escape(version)} ", readme, re.MULTILINE), "changelog entry missing"
    assert f"v{version} (" in spec["info"]["description"]


def test_every_operation_id_is_unique_and_every_operation_is_documented() -> None:
    spec = yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))
    ids: list[str] = []
    for path, item in spec["paths"].items():
        for method, operation in item.items():
            if method not in METHODS:
                continue
            assert operation.get("operationId"), (path, method)
            assert operation.get("description") or operation.get("summary"), (path, method)
            assert operation.get("responses"), (path, method)
            ids.append(operation["operationId"])
    assert len(ids) == len(set(ids))


def test_no_model_change_is_missing_a_migration() -> None:
    call_command("makemigrations", check=True, dry_run=True, verbosity=0)


@pytest.mark.parametrize(
    "module",
    [
        "services.migrations.0006_bsv1_5_payment_snapshot",
        "shop_accounts.migrations.0001_bst2_1_customer_accounts_and_carts",
    ],
)
def test_the_newest_migrations_are_additive_only(module: str) -> None:
    """New tables, columns, indexes and constraints; a constraint may be replaced by a wider one. Never a drop
    of a table or column, a rename or raw SQL (plan section 12: additive only)."""
    migration = importlib.import_module(module).Migration
    allowed = {"CreateModel", "AddField", "AddIndex", "AddConstraint", "RemoveConstraint", "AlterField"}
    kinds = {type(operation).__name__ for operation in migration.operations}
    assert kinds <= allowed, kinds - allowed
    removed = [op for op in migration.operations if type(op).__name__ == "RemoveConstraint"]
    added = {getattr(op, "constraint", None) and op.constraint.name for op in migration.operations}
    assert all(op.name in added for op in removed), "a removed constraint must be re-added"


# ---- the Sprint 3 and Sprint 4 flows together -----------------------------------------------------


def test_sale_receipt_adjustment_and_reversal_keep_one_consistent_ledger(
    users: dict[str, Any], locations: dict[str, Any], laptop: Item
) -> None:
    a = locations["a"]
    ba = at_branch(users, "ba", a)
    sold = sell(ba, laptop, "90.00")
    assert sold.status_code == 201, sold.content
    pdf = ba.get(f"/api/v1/receipts/{sold.json()['receipt_number']}/pdf/")
    assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF")
    assert on_hand(a, laptop) == 9

    fs = client_as(users["fs"])
    assert call(fs, "PUT", "/api/v1/working-branch/", {"branch_id": a.pk}).status_code == 200
    made = file(fs, "damage", [line(laptop, 2)], "dropped").json()
    assert on_hand(a, laptop) == 9  # nothing moves until approved
    approved = decide(ba, made["id"])
    assert approved.status_code == 200, approved.content
    assert on_hand(a, laptop) == 7

    undo = call(
        ba,
        "POST",
        "/api/v1/branch-adjustments/",
        {
            "reason_type": "reversal",
            "reason": "counted wrong",
            "reverses_id": approved.json()["decision"]["adjustment_id"],
        },
    )
    assert undo.status_code == 201, undo.content
    assert decide(client_as(users["sa"]), undo.json()["id"]).status_code == 200
    assert on_hand(a, laptop) == 9

    # the ledger adds up to the balance, for every bucket, and every posting has an audit row
    for row in StockBalance.objects.all():
        total = (
            StockMovement.objects.filter(location=row.location, item=row.item, bucket="on_hand").aggregate(
                t=Sum("quantity_delta")
            )["t"]
            or 0
        )
        assert total == row.on_hand, (row.location_id, row.item_id)
    assert AuditEvent.objects.filter(action="stock_adjusted").count() == 2
    assert Sale.objects.count() == 1


def test_a_stock_balance_is_never_negative_after_the_whole_flow(
    users: dict[str, Any], locations: dict[str, Any], laptop: Item
) -> None:
    ba = at_branch(users, "ba", locations["a"])
    results = [sell(ba, laptop, "90.00").status_code for _ in range(12)]
    assert results.count(201) == 10 and results.count(409) + results.count(400) == 2
    assert on_hand(locations["a"], laptop) == 0
    assert not StockBalance.objects.filter(on_hand__lt=0).exists()


def test_services_payments_and_store_carts_never_move_stock(
    users: dict[str, Any], locations: dict[str, Any], laptop: Item
) -> None:
    from services.models import QuoteState
    from tests.test_bsv1_3_jobs import at, make_job, make_quote

    before = StockMovement.objects.count(), on_hand(locations["a"], laptop)
    job = at(make_job(locations, users), "approved")
    make_quote(job, QuoteState.APPROVED, "500.00")
    ba = client_as(users["ba"])
    r = call(
        ba,
        "POST",
        f"/api/v1/service-jobs/{job.pk}/payments/",
        {"kind": "deposit", "payment_method": "cash", "amount": "100.00"},
    )
    assert r.status_code == 201, r.content
    guest = APIClient().post("/api/v1/shop/guest-carts/", {}, format="json").json()
    carts = APIClient()
    carts.credentials(HTTP_X_GUEST_CART=guest["token"])
    assert (
        carts.put(f"/api/v1/shop/cart/lines/{laptop.pk}/", {"quantity": 3}, format="json").status_code == 200
    )
    assert (
        carts.patch("/api/v1/shop/cart/", {"pickup_branch_id": locations["a"].pk}, format="json").status_code
        == 200
    )
    body = carts.get("/api/v1/shop/cart/").json()
    assert body["can_checkout"] is True
    after = StockMovement.objects.count(), on_hand(locations["a"], laptop)
    assert before == after
    balance = StockBalance.objects.get(location=locations["a"], item=laptop)
    assert balance.reserved == 0  # the cart reserves nothing


# ---- the unchanged edges --------------------------------------------------------------------------


def test_health_and_the_removed_admin_surface() -> None:
    client = APIClient()
    assert client.get("/health/").status_code == 200
    assert client.get("/admin/").status_code == 404 and client.get("/admin/login/").status_code == 404


def test_the_overdue_reminder_job_still_runs_clean_when_nothing_is_overdue() -> None:
    from io import StringIO

    out = StringIO()
    call_command("send_overdue_reminders", stdout=out)
    call_command("send_overdue_reminders", stdout=out)  # twice: still nothing, never an error
    assert not AuditEvent.objects.filter(action="dispatch_overdue").exists()


def test_the_services_module_is_off_by_default_and_the_store_is_not_behind_it(
    settings: Any, users: dict[str, Any]
) -> None:
    settings.SERVICES_ENABLED = False
    assert call(client_as(users["sa"]), "get", "/api/v1/service-jobs/").status_code == 404
    assert APIClient().post("/api/v1/shop/guest-carts/", {}, format="json").status_code == 201


def test_staff_and_customer_authentication_stay_separate(users: dict[str, Any]) -> None:
    guest = APIClient().post("/api/v1/shop/guest-carts/", {}, format="json").json()
    assert client_as(users["sa"]).get("/api/v1/shop/cart/").status_code == 401
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Customer {guest['token']}")
    assert client.get("/api/v1/auth/me/").status_code in (401, 403)

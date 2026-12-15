"""Every operation in docs/api/openapi.yaml, for every role: permitted -> 2xx, refused -> 403, never a 5xx.

Also: every write needs a valid Idempotency-Key (400 without or with a malformed one, same key replays),
and the CORS preflight a browser sends for every write path is answered 200 with the headers allowed.
The expected role sets below are written from docs/design/PERMISSION_TABLE.md, not read from the code.
"""

import io
import re
import uuid
from collections.abc import Callable
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
import yaml
from django.core.files.uploadedfile import SimpleUploadedFile
from PIL import Image
from rest_framework.test import APIClient

from inventory.models import Attribute, BranchPrice, Category, Item, ItemPrice, ItemStatus
from tests import factories
from tests.api import client_as
from tests.test_b6_sales import stock
from tests.test_items_api import body as item_body

SPEC = yaml.safe_load((Path(__file__).resolve().parent.parent / "docs/api/openapi.yaml").read_text("utf-8"))
WRITE = {"post", "put", "patch", "delete"}
SA, WA, BA, FS, CW = "sa", "wa", "ba", "fs", "cw"
EVERYONE = {"sa", "wa", "ba", "fs", "cw"}
NO_KEY = {
    ("POST", "/api/v1/auth/login/"),
    ("POST", "/api/v1/auth/logout/"),
    ("POST", "/api/v1/auth/password/"),
}
pytestmark = pytest.mark.django_db

Built = tuple[str, Any, str]  # url, body (dict or query for GET), format: json | multipart


def png() -> SimpleUploadedFile:
    buf = io.BytesIO()
    Image.new("RGB", (4, 4), "red").save(buf, "PNG")
    return SimpleUploadedFile("photo.png", buf.getvalue(), content_type="image/png")


def csv_upload(w: dict[str, Any]) -> dict[str, Any]:
    header = "sku,category,opening_quantity,unit_cost"
    text = f"{header}\n,Laptop,3,100.00\n"
    return {"file": SimpleUploadedFile("s.csv", text.encode()), "dry_run": "true", "location_id": w["wh"].pk}


def _inactive_branch(w: dict[str, Any]) -> str:
    """Activate needs an inactive branch."""
    type(w["b"]).objects.filter(pk=w["b"].pk).update(is_active=False)
    return f"/api/v1/branches/{w['b'].pk}/activate/"


def _inactive_location(w: dict[str, Any]) -> str:
    return _inactive_branch(w).replace("/branches/", "/locations/")


def _attribute(w: dict[str, Any]) -> Attribute:
    category = factories.category("Laptop")
    return Attribute.objects.get_or_create(
        category=category, internal_key="matrix_text", defaults={"name": "Matrix", "data_type": "text"}
    )[0]


def _category_ids() -> list[int]:
    return list(Category.objects.order_by("display_order", "id").values_list("pk", flat=True))


def _own_notification(w: dict[str, Any], role: str) -> str:
    """A notification addressed to the calling role's user (an unread one to mark read)."""
    from notifications.services import notify

    row = notify("matrix_probe", recipient=w["users"][role], payload={"n": 1})[0]
    return f"/api/v1/notifications/{row.pk}/read/"


def _override_url(w: dict[str, Any]) -> str:
    """Delete needs an existing branch override."""
    fields = {"min_price": "5.00", "max_price": "9.00", "reason": "Matrix"}
    BranchPrice.objects.get_or_create(item=w["item"], location=w["a"], defaults=fields)
    return f"/api/v1/items/{w['item'].pk}/price-overrides/{w['a'].pk}/"


def _adjustment_url(w: dict[str, Any]) -> str:
    """Read needs an existing adjustment at the warehouse (written by the Super Admin, in every scope)."""
    client = client_as(w["users"][SA])
    body = {"reason_type": "found", "reason": "Matrix", "lines": [{"item_id": w["item"].pk, "quantity": 1}]}
    made = client.post(
        "/api/v1/stock-adjustments/", body, format="json", HTTP_IDEMPOTENCY_KEY=str(uuid.uuid4())
    )
    assert made.status_code == 201, made.content
    return f"/api/v1/stock-adjustments/{made.json()['id']}/"


def _branch_request(w: dict[str, Any], role: str | None = None) -> int:
    """File a branch adjustment request at branch A as `role` (default: the Super Admin); returns its id."""
    who = role or SA
    client = client_for(who, w)
    body = {
        "branch_id": w["a"].pk,
        "reason_type": "found",
        "reason": "Matrix",
        "lines": [{"item_id": w["item"].pk, "quantity": 1}],
    }
    made = client.post(
        "/api/v1/branch-adjustments/", body, format="json", HTTP_IDEMPOTENCY_KEY=str(uuid.uuid4())
    )
    assert made.status_code == 201, made.content
    return int(made.json()["id"])


def _share_url(w: dict[str, Any], suffix: str = "") -> str:
    """A live share of the world's receipt; the token is fixed so the public URL is known."""
    from datetime import timedelta

    from django.utils import timezone

    from sales.models import Receipt, ReceiptShare
    from sales.sharing import hash_token

    token = "M" * 22
    now = timezone.now()
    ReceiptShare.objects.get_or_create(
        token_hash=hash_token(token),
        defaults={
            "receipt": Receipt.objects.get(number=w["receipt"]),
            "channel": "link",
            "created_by": w["users"][SA],
            "created_at": now,
            "expires_at": now + timedelta(days=3),
        },
    )
    return f"/api/v1/public/receipts/{token}/{suffix}"


def _revoke_url(w: dict[str, Any]) -> str:
    from datetime import timedelta
    from uuid import uuid4

    from django.utils import timezone

    from sales.models import Receipt, ReceiptShare

    now = timezone.now()
    row = ReceiptShare.objects.create(
        receipt=Receipt.objects.get(number=w["receipt"]),
        token_hash=uuid4().hex + uuid4().hex,
        channel="link",
        created_by=w["users"][SA],
        created_at=now,
        expires_at=now + timedelta(days=3),
    )
    return f"/api/v1/receipts/{w['receipt']}/shares/{row.pk}/revoke/"


def _stored_report_url(w: dict[str, Any]) -> str:
    import hashlib
    from datetime import date

    from reports.models import GeneratedReport

    content = b"a,b\n1,2\n"
    row = GeneratedReport.objects.get_or_create(
        kind="sales",
        period="daily",
        period_key="2026-12-04",
        location=w["a"],
        file_format="csv",
        defaults={
            "date_from": date(2026, 12, 4),
            "date_to": date(2026, 12, 4),
            "content": content,
            "size": len(content),
            "sha256": hashlib.sha256(content).hexdigest(),
        },
    )[0]
    return f"/api/v1/report-history/{row.pk}/download/"


def _pending_request(w: dict[str, Any]) -> int:
    from inventory.models import PriceChangeRequest

    PriceChangeRequest.objects.filter(item=w["item"], location=w["a"], status="pending").delete()
    return PriceChangeRequest.objects.create(
        item=w["item"],
        location=w["a"],
        proposed_max=Decimal("3600.00"),
        proposed_min=Decimal("3400.00"),
        reason="Matrix",
        requested_by=w["users"][BA],
    ).pk


def _window_url(w: dict[str, Any]) -> str:
    from datetime import timedelta

    from inventory.models import PriceWindow
    from inventory.pricing import accra_today

    row = PriceWindow.objects.create(
        item=w["item"],
        location=None,
        min_price=Decimal("10.00"),
        max_price=Decimal("20.00"),
        starts_on=accra_today(),
        ends_on=accra_today() + timedelta(days=1),
        reason="Matrix",
    )
    return f"/api/v1/items/{w['item'].pk}/price-windows/{row.pk}/"


def _two_images(w: dict[str, Any]) -> list[int]:
    from inventory.models import ItemImage

    while ItemImage.objects.filter(item=w["item"]).count() < 2:
        ItemImage.objects.create(
            item=w["item"], path=f"items/m{ItemImage.objects.count()}.png", position=ItemImage.objects.count()
        )
    return list(
        ItemImage.objects.filter(item=w["item"]).order_by("position", "id").values_list("pk", flat=True)
    )


# (method, path template) -> (roles that may do it, builder(w, role) -> (url, body, format))
def _published_item(w: dict[str, Any]) -> int:
    """The world's item, switched on online so the public detail answers 200."""
    type(w["item"]).objects.filter(pk=w["item"].pk).update(show_on_website=True)
    return int(w["item"].pk)


def _published_slug(w: dict[str, Any]) -> str:
    """The world's item, online with a readable address (BST6.1)."""
    from shop.models import ItemOnline

    _published_item(w)
    ItemOnline.objects.update_or_create(item=w["item"], defaults={"slug": "matrix-item"})
    return "matrix-item"


def _live_key(w: dict[str, Any]) -> int:
    from shop.models import ApiKey

    key, _ = ApiKey.objects.get_or_create(
        key_hash="0" * 64, defaults={"name": "Matrix", "prefix": "p4l_matrix", "created_by": w["users"][SA]}
    )
    key.revoked_at = None
    key.save()
    return int(key.pk)


def _service_type() -> int:
    from services.models import ServiceType

    return int(ServiceType.objects.get(name="Repair").pk)


def _service_job(w: dict[str, Any]) -> int:
    """One job at branch A (where Front Staff, Branch Admin and the Super Admin work in the matrix)."""
    from services.models import Series, ServiceJob, ServiceType
    from services.numbering import next_number

    existing = ServiceJob.objects.filter(device_description="Matrix device").first()
    if existing is not None:
        ServiceJob.objects.filter(pk=existing.pk).update(status="received", version=1)
        return int(existing.pk)
    number, _ = next_number(Series.JOB)
    job = ServiceJob.objects.create(
        number=number,
        location=w["a"],
        customer_id=w["customer"],
        service_type=ServiceType.objects.get(name="Repair"),
        created_by=w["users"][BA],
        device_description="Matrix device",
        fault_reported="Matrix fault",
        provider_type="in_house",
        technician=w["users"][BA],
    )
    return int(job.pk)


def _quote_job(w: dict[str, Any], state: str | None, *, job_status: str = "diagnosing") -> int:
    """The matrix job with exactly one quote revision in `state` (none when None), job in `job_status`."""
    from decimal import Decimal as D

    from services.models import ServiceJob, ServiceQuote, ServiceQuoteLine

    job_id = _service_job(w)
    ServiceQuoteLine.objects.filter(quote__job_id=job_id).delete()
    ServiceQuote.objects.filter(job_id=job_id).delete()
    ServiceJob.objects.filter(pk=job_id).update(status=job_status)
    if state is not None:
        job = ServiceJob.objects.get(pk=job_id)
        quote = ServiceQuote.objects.create(
            job=job,
            revision=1,
            state=state,
            total=D("100.00"),
            subtotal=D("100.00"),
            created_by=w["users"][BA],
            valid_until=_accra_today() + _days(10),
        )
        ServiceQuoteLine.objects.create(
            quote=quote,
            line_type="labour",
            description="Matrix",
            quantity=1,
            unit_price=D("100.00"),
            line_total=D("100.00"),
        )
    return job_id


def _days(n: int) -> Any:
    from datetime import timedelta

    return timedelta(days=n)


def _accra_today() -> Any:
    from inventory.pricing import accra_today

    return accra_today()


def _part_job(w: dict[str, Any]) -> tuple[int, int, int]:
    """(job id, a part on it with 100 units outstanding, the stock item id): job at branch A, in progress."""
    from inventory.models import Item, ItemStatus
    from services.models import ServiceJob, ServiceJobPart, ServicePartReturn
    from stock_ledger.models import Bucket, MovementType, SourceType
    from stock_ledger.services import StockChange, post_stock_changes

    job_id = _service_job(w)
    ServiceJob.objects.filter(pk=job_id).update(status="in_progress")
    item, _ = Item.objects.get_or_create(
        sku="MATRIX-PART",
        defaults={"name": "Matrix part", "category": w["item"].category, "status": ItemStatus.ACTIVE},
    )
    if not item.balances.filter(location=w["a"], on_hand__gte=1000).exists():
        post_stock_changes(
            [
                StockChange(
                    location=w["a"],
                    item=item,
                    bucket=Bucket.ON_HAND,
                    delta=1000,
                    movement_type=MovementType.OPENING_BALANCE,
                    source_type=SourceType.CSV_IMPORT,
                    source_id=880_000 + item.balances.count(),
                    source_line_id=1,
                )
            ],
            actor=None,
        )
    ServicePartReturn.objects.filter(part__job_id=job_id).delete()
    ServiceJobPart.objects.filter(job_id=job_id).delete()
    part = ServiceJobPart.objects.create(
        job_id=job_id,
        item=item,
        location=w["a"],
        quantity=100,
        unit_cost=Decimal("5.0000"),
        issued_by=w["users"][BA],
    )
    return job_id, int(part.pk), int(item.pk)


def _paid_job(w: dict[str, Any]) -> tuple[int, int]:
    """(job id, a fresh payment on it): the job has an approved quote of 100000.00 and no work started."""
    from decimal import Decimal

    from sales.models import PaymentMethod
    from services.models import (
        PaymentKind,
        QuoteState,
        Series,
        ServiceJob,
        ServicePayment,
        ServiceQuote,
    )
    from services.numbering import next_number

    job_id = _service_job(w)
    job = ServiceJob.objects.get(pk=job_id)
    ServiceQuote.objects.get_or_create(
        job=job,
        revision=1,
        defaults={
            "state": QuoteState.APPROVED,
            "total": Decimal("100000.00"),
            "subtotal": Decimal("100000.00"),
            "created_by": w["users"][BA],
        },
    )
    _, number = next_number(Series.RECEIPT)
    payment = ServicePayment.objects.create(
        job=job,
        kind=PaymentKind.DEPOSIT,
        method=PaymentMethod.objects.get(code="cash"),
        amount=Decimal("5.00"),
        received_by=w["users"][BA],
        receipt_number=number,
    )
    return job_id, int(payment.pk)


def _job_body(w: dict[str, Any], role: str) -> dict[str, Any]:
    from services.models import ServiceCustomerBranch, ServiceType

    ServiceCustomerBranch.objects.get_or_create(customer_id=w["customer"], location=w["a"])
    body: dict[str, Any] = {
        "customer_id": w["customer"],
        "service_type_id": ServiceType.objects.get(name="Repair").pk,
        "device_description": "Matrix device 2",
        "fault_reported": "Matrix fault",
    }
    if role in (SA, WA):
        body["location_id"] = w["a"].pk
    return body


def _cms_block(*, published: bool = False, image: bool = False, edited: bool = False) -> int:
    """One CMS banner for the matrix, in the state the operation needs (fresh per call)."""
    from accounts.models import User
    from shop.cms import snapshot
    from shop.models import CmsBlock, CmsRevision

    actor = User.objects.get(login_id="SA-0001")
    block = CmsBlock.objects.filter(title="Matrix block").first()
    if block is None:
        block = CmsBlock.objects.create(kind="banner", title="Matrix block", created_by=actor)
        CmsRevision.objects.create(block=block, version=1, snapshot=snapshot(block), actor=actor)
    CmsBlock.objects.filter(pk=block.pk).update(
        status="published" if published else "draft",
        image="cms/matrix.png" if image else "",
        alt_text="Matrix" if image else "",
        version=2 if edited else 1,
    )
    if edited and not CmsRevision.objects.filter(block=block, version=2).exists():
        CmsRevision.objects.create(block=block, version=2, snapshot=snapshot(block), actor=actor)
    return int(block.pk)


def _cms_page() -> str:
    from accounts.models import User
    from shop.models import CmsBlock

    actor = User.objects.get(login_id="SA-0001")
    CmsBlock.objects.get_or_create(
        kind="page",
        slug="matrix-page",
        defaults={"title": "Matrix", "body": "Body", "status": "published", "created_by": actor},
    )
    return "matrix-page"


def _cms_preview() -> str:
    from django.db import transaction

    from accounts.models import User
    from shop.cms import make_preview_token
    from shop.models import CmsBlock

    sa = User.objects.get(login_id="SA-0001")
    block = CmsBlock.objects.create(kind="banner", title="Preview", created_by=sa)
    with transaction.atomic():
        make_preview_token(None, sa, block.pk, "matrix-preview-token")
    return "matrix-preview-token"


def u(path: str, **ids: Any) -> str:
    return path.format(**ids)


OPS: dict[tuple[str, str], tuple[set[str], Callable[[dict[str, Any], str], Built]]] = {
    ("GET", "/health/"): (EVERYONE, lambda w, r: ("/health/", None, "json")),
    ("GET", "/api/v1/auth/csrf/"): (EVERYONE, lambda w, r: ("/api/v1/auth/csrf/", None, "json")),
    ("POST", "/api/v1/auth/login/"): (EVERYONE, lambda w, r: ("/api/v1/auth/login/", {}, "json")),  # own test
    ("POST", "/api/v1/auth/logout/"): (EVERYONE, lambda w, r: ("/api/v1/auth/logout/", {}, "json")),
    ("GET", "/api/v1/auth/me/"): (EVERYONE, lambda w, r: ("/api/v1/auth/me/", None, "json")),
    ("POST", "/api/v1/auth/password/"): (
        EVERYONE,
        lambda w, r: (
            "/api/v1/auth/password/",
            {"current_password": w["password"], "new_password": "n" * 12},
            "json",
        ),
    ),
    ("GET", "/api/v1/working-branch/"): ({SA, FS}, lambda w, r: ("/api/v1/working-branch/", None, "json")),
    ("PUT", "/api/v1/working-branch/"): (
        {SA, FS},
        lambda w, r: ("/api/v1/working-branch/", {"branch_id": w["a"].pk}, "json"),
    ),
    ("GET", "/api/v1/branches/"): (EVERYONE, lambda w, r: ("/api/v1/branches/", None, "json")),
    ("POST", "/api/v1/branches/"): (
        {SA},
        lambda w, r: (
            "/api/v1/branches/",
            {"code": "NEW", "name": "New Branch", "branch_type": "branch"},
            "json",
        ),
    ),
    ("GET", "/api/v1/branches/{id}/"): (
        EVERYONE,
        lambda w, r: (f"/api/v1/branches/{w['b'].pk}/", None, "json"),
    ),
    ("PATCH", "/api/v1/branches/{id}/"): (
        {SA},
        lambda w, r: (f"/api/v1/branches/{w['b'].pk}/", {"name": "Renamed B"}, "json"),
    ),
    ("POST", "/api/v1/branches/{id}/deactivate/"): (
        {SA},
        lambda w, r: (f"/api/v1/branches/{w['b'].pk}/deactivate/", {}, "json"),
    ),
    ("POST", "/api/v1/branches/{id}/activate/"): (
        {SA},
        lambda w, r: (_inactive_branch(w), {}, "json"),
    ),
    ("GET", "/api/v1/locations/"): (EVERYONE, lambda w, r: ("/api/v1/locations/", None, "json")),
    ("POST", "/api/v1/locations/"): (
        {SA},
        lambda w, r: (
            "/api/v1/locations/",
            {"code": "NEW", "name": "New Branch", "location_type": "branch"},
            "json",
        ),
    ),
    ("GET", "/api/v1/locations/{id}/"): (
        EVERYONE,
        lambda w, r: (f"/api/v1/locations/{w['b'].pk}/", None, "json"),
    ),
    ("PATCH", "/api/v1/locations/{id}/"): (
        {SA},
        lambda w, r: (f"/api/v1/locations/{w['b'].pk}/", {"name": "Renamed B"}, "json"),
    ),
    ("POST", "/api/v1/locations/{id}/deactivate/"): (
        {SA},
        lambda w, r: (f"/api/v1/locations/{w['b'].pk}/deactivate/", {}, "json"),
    ),
    ("POST", "/api/v1/locations/{id}/activate/"): (
        {SA},
        lambda w, r: (_inactive_location(w), {}, "json"),
    ),
    ("GET", "/api/v1/users/"): ({SA, WA, BA}, lambda w, r: ("/api/v1/users/", None, "json")),
    ("POST", "/api/v1/users/"): (
        {SA},
        lambda w, r: (
            "/api/v1/users/",
            {"full_name": "Matrix Person", "roles": ["central_warehouse"]},
            "json",
        ),
    ),
    ("GET", "/api/v1/users/{id}/"): (
        {SA, WA, BA},
        lambda w, r: (
            f"/api/v1/users/{w['users'][r].pk}/",
            None,
            "json",
        ),  # their own record is in their scope
    ),
    ("PATCH", "/api/v1/users/{id}/"): (
        {SA},
        lambda w, r: (f"/api/v1/users/{w['target'].pk}/", {"full_name": "Renamed Person"}, "json"),
    ),
    ("POST", "/api/v1/users/{id}/reset-password/"): (
        {SA},
        lambda w, r: (f"/api/v1/users/{w['target'].pk}/reset-password/", {}, "json"),
    ),
    ("POST", "/api/v1/users/{id}/status/"): (
        {SA},
        lambda w, r: (f"/api/v1/users/{w['target'].pk}/status/", {"status": "suspended"}, "json"),
    ),
    ("GET", "/api/v1/users/{id}/permissions/"): (
        {SA},
        lambda w, r: (f"/api/v1/users/{w['target'].pk}/permissions/", None, "json"),
    ),
    ("PUT", "/api/v1/users/{id}/permissions/"): (
        {SA},
        lambda w, r: (
            f"/api/v1/users/{w['target'].pk}/permissions/",
            {"permissions": ["discount"]},
            "json",
        ),
    ),
    ("GET", "/api/v1/dashboard/"): ({SA, WA, BA}, lambda w, r: ("/api/v1/dashboard/", None, "json")),
    ("GET", "/api/v1/categories/"): (EVERYONE, lambda w, r: ("/api/v1/categories/", None, "json")),
    ("POST", "/api/v1/categories/"): (
        {SA, WA},
        lambda w, r: ("/api/v1/categories/", {"internal_key": "tablet", "name": "Tablet"}, "json"),
    ),
    ("POST", "/api/v1/categories/reorder/"): (
        {SA, WA},
        lambda w, r: ("/api/v1/categories/reorder/", {"ids": _category_ids()[::-1]}, "json"),
    ),
    ("GET", "/api/v1/categories/{id}/"): (
        EVERYONE,
        lambda w, r: (f"/api/v1/categories/{w['item'].category_id}/", None, "json"),
    ),
    ("PATCH", "/api/v1/categories/{id}/"): (
        {SA, WA},
        lambda w, r: (f"/api/v1/categories/{w['item'].category_id}/", {"name": "Laptops"}, "json"),
    ),
    ("GET", "/api/v1/categories/{id}/attributes/"): (
        EVERYONE,
        lambda w, r: (f"/api/v1/categories/{w['item'].category_id}/attributes/", None, "json"),
    ),
    ("POST", "/api/v1/categories/{id}/attributes/"): (
        {SA, WA},
        lambda w, r: (
            f"/api/v1/categories/{w['item'].category_id}/attributes/",
            {"internal_key": "ram", "name": "RAM", "data_type": "text"},
            "json",
        ),
    ),
    ("POST", "/api/v1/categories/{id}/attributes/reorder/"): (
        {SA, WA},
        lambda w, r: (
            f"/api/v1/categories/{w['item'].category_id}/attributes/reorder/",
            {"ids": [_attribute(w).pk]},
            "json",
        ),
    ),
    ("PATCH", "/api/v1/categories/{id}/attributes/{attribute_id}/"): (
        {SA, WA},
        lambda w, r: (
            f"/api/v1/categories/{w['item'].category_id}/attributes/{_attribute(w).pk}/",
            {"name": "Renamed"},
            "json",
        ),
    ),
    ("GET", "/api/v1/items/"): (EVERYONE, lambda w, r: ("/api/v1/items/", None, "json")),
    ("POST", "/api/v1/items/"): (
        {SA, WA},
        lambda w, r: ("/api/v1/items/", item_body(), "json"),
    ),
    # B13.10, B13.11, B13.12: assignments, adjustments and transfers (matrix M8, M9, M10)
    ("POST", "/api/v1/assignments/"): (
        {SA, WA, CW},
        lambda w, r: (
            "/api/v1/assignments/",
            {
                "branches": [
                    {"destination_id": w["a"].pk, "lines": [{"item_id": w["item"].pk, "quantity": 1}]}
                ]
            },
            "json",
        ),
    ),
    ("POST", "/api/v1/transfers/"): (
        {SA, BA},
        lambda w, r: (
            "/api/v1/transfers/",
            {
                "origin_id": w["a"].pk,
                "destination_id": w["b"].pk,
                "lines": [{"item_id": w["item"].pk, "quantity": 1}],
            },
            "json",
        ),
    ),
    ("GET", "/api/v1/stock-adjustments/"): (
        {SA, WA, CW},
        lambda w, r: ("/api/v1/stock-adjustments/", None, "json"),
    ),
    ("POST", "/api/v1/stock-adjustments/"): (
        {SA, WA, CW},
        lambda w, r: (
            "/api/v1/stock-adjustments/",
            {"reason_type": "found", "reason": "Matrix", "lines": [{"item_id": w["item"].pk, "quantity": 1}]},
            "json",
        ),
    ),
    ("GET", "/api/v1/stock-adjustments/{id}/"): (
        {SA, WA, CW},
        lambda w, r: (_adjustment_url(w), None, "json"),
    ),
    ("GET", "/api/v1/branch-adjustments/"): (
        {SA, BA, FS},
        lambda w, r: ("/api/v1/branch-adjustments/", None, "json"),
    ),
    ("POST", "/api/v1/branch-adjustments/"): (
        {SA, BA, FS},
        lambda w, r: (
            "/api/v1/branch-adjustments/",
            {
                "branch_id": w["a"].pk,
                "reason_type": "found",
                "reason": "Matrix",
                "lines": [{"item_id": w["item"].pk, "quantity": 1}],
            },
            "json",
        ),
    ),
    ("GET", "/api/v1/branch-adjustments/{id}/"): (
        {SA, BA, FS},
        lambda w, r: (
            f"/api/v1/branch-adjustments/{_branch_request(w, r if r in (SA, BA, FS) else SA)}/",
            None,
            "json",
        ),
    ),
    ("POST", "/api/v1/branch-adjustments/{id}/decision/"): (
        {SA, BA},
        lambda w, r: (
            f"/api/v1/branch-adjustments/{_branch_request(w)}/decision/",
            {"decision": "approved"},
            "json",
        ),
    ),
    ("GET", "/api/v1/costed-items/"): ({SA, WA}, lambda w, r: ("/api/v1/costed-items/", None, "json")),
    ("GET", "/api/v1/costed-items/{id}/"): (
        {SA, WA},
        lambda w, r: (f"/api/v1/costed-items/{w['item'].pk}/", None, "json"),
    ),
    ("GET", "/api/v1/items/{id}/"): (EVERYONE, lambda w, r: (f"/api/v1/items/{w['item'].pk}/", None, "json")),
    ("PATCH", "/api/v1/items/{id}/"): (
        {SA, WA},
        lambda w, r: (f"/api/v1/items/{w['item'].pk}/", {"model_name": "Changed"}, "json"),
    ),
    ("POST", "/api/v1/items/{id}/status/"): (
        {SA, WA},
        lambda w, r: (f"/api/v1/items/{w['item'].pk}/status/", {"status": "discontinued"}, "json"),
    ),
    ("PUT", "/api/v1/items/{id}/image/"): (
        {SA, WA},
        lambda w, r: (f"/api/v1/items/{w['item'].pk}/image/", {"image": png()}, "multipart"),
    ),
    ("GET", "/api/v1/items/{id}/branch-availability/"): (
        EVERYONE,
        lambda w, r: (f"/api/v1/items/{w['item'].pk}/branch-availability/", None, "json"),
    ),
    ("GET", "/api/v1/items/{id}/price-overrides/"): (
        {SA, WA},
        lambda w, r: (f"/api/v1/items/{w['item'].pk}/price-overrides/", None, "json"),
    ),
    ("PUT", "/api/v1/items/{id}/price-overrides/"): (
        {SA, WA},
        lambda w, r: (
            f"/api/v1/items/{w['item'].pk}/price-overrides/",
            {"branch_ids": [w["a"].pk], "min_price": "5.00", "max_price": "9.00", "reason": "Matrix"},
            "json",
        ),
    ),
    ("DELETE", "/api/v1/items/{id}/price-overrides/{branch_id}/"): (
        {SA, WA},
        lambda w, r: (_override_url(w), None, "json"),
    ),
    ("GET", "/api/v1/stock/"): (EVERYONE, lambda w, r: ("/api/v1/stock/", None, "json")),
    ("GET", "/api/v1/stock/movements/"): (EVERYONE, lambda w, r: ("/api/v1/stock/movements/", None, "json")),
    ("GET", "/api/v1/costed-stock/"): ({SA, WA}, lambda w, r: ("/api/v1/costed-stock/", None, "json")),
    ("GET", "/api/v1/goods-receipts/"): (
        {SA, WA, CW},
        lambda w, r: ("/api/v1/goods-receipts/", None, "json"),
    ),
    ("POST", "/api/v1/goods-receipts/"): (
        {SA, WA, CW},  # M7: central_warehouse acts in every warehouse (D10)
        lambda w, r: (
            "/api/v1/goods-receipts/",
            {
                "warehouse_id": w["wh"].pk,
                "supplier_name": "Acme",
                "lines": [{"item_id": w["item"].pk, "quantity": 1, "unit_cost": "10.00"}],
            },
            "json",
        ),
    ),
    ("GET", "/api/v1/goods-receipts/{id}/"): (
        {SA, WA, CW},
        lambda w, r: (f"/api/v1/goods-receipts/{w['grn']}/", None, "json"),
    ),
    ("GET", "/api/v1/dispatches/"): (  # M6: Front Staff have no dispatch reads
        {SA, WA, BA, CW},
        lambda w, r: ("/api/v1/dispatches/", None, "json"),
    ),
    ("POST", "/api/v1/dispatches/"): (
        {SA, WA, CW},  # M9
        lambda w, r: (
            "/api/v1/dispatches/",
            {
                "warehouse_id": w["wh"].pk,
                "destination_id": w["a"].pk,
                "lines": [{"item_id": w["item"].pk, "quantity": 1}],
            },
            "json",
        ),
    ),
    ("GET", "/api/v1/dispatches/waiting/"): (
        {SA, BA, FS},
        lambda w, r: ("/api/v1/dispatches/waiting/", {"branch_id": w["a"].pk} if r == SA else None, "json"),
    ),
    ("GET", "/api/v1/dispatches/{id}/"): (
        {SA, WA, BA, CW},
        lambda w, r: (f"/api/v1/dispatches/{w['d1']}/", None, "json"),
    ),
    ("POST", "/api/v1/dispatches/{id}/receive/"): (
        {SA, BA},  # M11: the Front Staff grant is retired (own test)
        lambda w, r: (
            f"/api/v1/dispatches/{w['d1']}/receive/",
            {
                "decision": "approve_all",
                "lines": [{"line_id": w["d1_line"], "qty_received": 2, "qty_accepted": 2}],
            },
            "json",
        ),
    ),
    ("GET", "/api/v1/shortfalls/"): ({SA, WA, BA}, lambda w, r: ("/api/v1/shortfalls/", None, "json")),
    ("POST", "/api/v1/shortfalls/{id}/resolve/"): (
        {SA, WA, BA},
        lambda w, r: (
            f"/api/v1/shortfalls/{w['short_line']}/resolve/",
            {"resolution": "return_to_sender", "quantity": 1, "note": "Back to the warehouse"},
            "json",
        ),
    ),
    ("GET", "/api/v1/activity-log/"): ({SA, WA, BA}, lambda w, r: ("/api/v1/activity-log/", None, "json")),
    ("GET", "/api/v1/activity-log/export/"): (
        {SA, WA, BA},
        lambda w, r: ("/api/v1/activity-log/export/", None, "json"),
    ),
    ("GET", "/api/v1/notifications/"): (EVERYONE, lambda w, r: ("/api/v1/notifications/", None, "json")),
    ("POST", "/api/v1/notifications/read-all/"): (
        EVERYONE,
        lambda w, r: ("/api/v1/notifications/read-all/", {}, "json"),
    ),
    ("POST", "/api/v1/notifications/{id}/read/"): (
        EVERYONE,
        lambda w, r: (_own_notification(w, r), {}, "json"),
    ),
    ("GET", "/api/v1/sales/"): ({SA, BA, FS}, lambda w, r: ("/api/v1/sales/", None, "json")),
    ("POST", "/api/v1/sales/"): (
        {SA, BA, FS},
        lambda w, r: (
            "/api/v1/sales/",
            {
                "payment_method": "cash",
                "customer": {"name": "Ama Mensah", "phone": "0244123456"},
                "lines": [{"item_id": w["item"].pk, "quantity": 1}],
            },
            "json",
        ),
    ),
    ("GET", "/api/v1/sales/{id}/"): (
        {SA, BA, FS},
        lambda w, r: (f"/api/v1/sales/{w['sale']}/", None, "json"),
    ),
    ("POST", "/api/v1/sales/{id}/cancel/"): (
        {SA, BA},
        lambda w, r: (f"/api/v1/sales/{w['sale']}/cancel/", {"reason": "Customer changed mind"}, "json"),
    ),
    ("GET", "/api/v1/sales/{id}/receipts/"): (  # B14.11
        {SA, BA, FS},
        lambda w, r: (f"/api/v1/sales/{w['sale']}/receipts/", None, "json"),
    ),
    # contract 0.11.0: receipt PDF (B14.13) and the two reports (B14.15, B14.16)
    ("GET", "/api/v1/receipts/{number}/pdf/"): (
        {SA, BA, FS},
        lambda w, r: (f"/api/v1/receipts/{w['receipt']}/pdf/", None, "json"),
    ),
    ("GET", "/api/v1/reports/sales/"): (
        {SA, BA},
        lambda w, r: ("/api/v1/reports/sales/", {"date_from": "2026-01-01", "date_to": "2026-12-31"}, "json"),
    ),
    ("GET", "/api/v1/reports/stock/"): (
        {SA, WA, BA, CW},
        lambda w, r: ("/api/v1/reports/stock/", {"date_from": "2026-01-01", "date_to": "2026-12-31"}, "json"),
    ),
    # B14.x additions published in contract 0.10.0
    ("GET", "/api/v1/assignments/"): ({SA, WA, BA, CW}, lambda w, r: ("/api/v1/assignments/", None, "json")),
    ("GET", "/api/v1/warehouse/summary/"): (
        {SA, WA, BA, CW},
        lambda w, r: ("/api/v1/warehouse/summary/", None, "json"),
    ),
    ("GET", "/api/v1/stock/branch-reconciliation/"): (
        {SA, WA, BA, CW},
        lambda w, r: ("/api/v1/stock/branch-reconciliation/", None, "json"),
    ),
    ("POST", "/api/v1/items/bulk-minimum/"): (
        {SA, WA},
        lambda w, r: (
            "/api/v1/items/bulk-minimum/",
            {"lines": [{"item_id": w["item"].pk, "min_price": "1.00"}], "reason": "Matrix"},
            "json",
        ),
    ),
    ("GET", "/api/v1/items/missing-minimum/"): (
        {SA, WA},
        lambda w, r: ("/api/v1/items/missing-minimum/", None, "json"),
    ),
    ("GET", "/api/v1/public/items/"): (EVERYONE, lambda w, r: ("/api/v1/public/items/", None, "json")),
    ("GET", "/api/v1/costed-sales/"): ({SA}, lambda w, r: ("/api/v1/costed-sales/", None, "json")),
    ("GET", "/api/v1/costed-sales/{id}/"): (
        {SA},
        lambda w, r: (f"/api/v1/costed-sales/{w['sale']}/", None, "json"),
    ),
    ("GET", "/api/v1/customers/"): (
        {SA, WA, BA, FS},
        lambda w, r: ("/api/v1/customers/", None, "json"),
    ),
    ("GET", "/api/v1/customers/{id}/"): (
        {SA, WA, BA, FS},
        lambda w, r: (f"/api/v1/customers/{w['customer']}/", None, "json"),
    ),
    ("PATCH", "/api/v1/customers/{id}/"): (
        {SA, WA},
        lambda w, r: (f"/api/v1/customers/{w['customer']}/", {"name": "Ama M."}, "json"),
    ),
    ("GET", "/api/v1/customers/{id}/sales/"): (
        {SA, WA, BA, FS},
        lambda w, r: (f"/api/v1/customers/{w['customer']}/sales/", None, "json"),
    ),
    ("POST", "/api/v1/item-imports/"): (
        {SA, WA},
        lambda w, r: ("/api/v1/item-imports/", csv_upload(w), "multipart"),
    ),
    # contract 1.2.0 (B17.2, B17.5)
    ("POST", "/api/v1/item-imports/review/"): (
        {SA, WA},
        lambda w, r: (
            "/api/v1/item-imports/review/",
            {k: v for k, v in csv_upload(w).items() if k != "dry_run"},
            "multipart",
        ),
    ),
    ("POST", "/api/v1/item-imports/confirm/"): (
        {SA, WA},
        lambda w, r: (
            "/api/v1/item-imports/confirm/",
            {
                "rows": [
                    {
                        "row": 2,
                        "cells": {"category": "Laptop", "opening_quantity": "3", "unit_cost": "100.00"},
                    }
                ],
                "location_id": w["wh"].pk,
            },
            "json",
        ),
    ),
    ("GET", "/api/v1/users/assignment-rules/"): (
        {SA},
        lambda w, r: ("/api/v1/users/assignment-rules/", None, "json"),
    ),
    # contract 1.0.0 (B15.2, B15.3, B15.7, B15.8, B15.9)
    ("GET", "/api/v1/receipts/{number}/shares/"): (
        {SA, BA, FS},
        lambda w, r: (f"/api/v1/receipts/{w['receipt']}/shares/", None, "json"),
    ),
    ("POST", "/api/v1/receipts/{number}/shares/"): (
        {SA, BA, FS},
        lambda w, r: (f"/api/v1/receipts/{w['receipt']}/shares/", {"channel": "link"}, "json"),
    ),
    ("POST", "/api/v1/receipts/{number}/shares/{id}/revoke/"): (
        {SA, BA, FS},
        lambda w, r: (_revoke_url(w), {}, "json"),
    ),
    ("GET", "/api/v1/public/receipts/{token}/"): (EVERYONE, lambda w, r: (_share_url(w), None, "json")),
    ("GET", "/api/v1/public/receipts/{token}/pdf/"): (
        EVERYONE,
        lambda w, r: (_share_url(w, "pdf/"), None, "json"),
    ),
    ("GET", "/api/v1/report-history/"): ({SA, BA}, lambda w, r: ("/api/v1/report-history/", None, "json")),
    ("GET", "/api/v1/report-history/{id}/download/"): (
        {SA, BA},
        lambda w, r: (_stored_report_url(w), None, "json"),
    ),
    ("GET", "/api/v1/price-requests/"): (
        {SA, WA, BA},
        lambda w, r: ("/api/v1/price-requests/", None, "json"),
    ),
    ("POST", "/api/v1/price-requests/"): (
        {BA},
        lambda w, r: (
            "/api/v1/price-requests/",
            {
                "item_id": w["item"].pk,
                "proposed_max": "3600.00",
                "proposed_min": "3400.00",
                "reason": "Matrix",
            },
            "json",
        ),
    ),
    ("POST", "/api/v1/price-requests/{id}/withdraw/"): (
        {BA},
        lambda w, r: (f"/api/v1/price-requests/{_pending_request(w)}/withdraw/", {}, "json"),
    ),
    ("POST", "/api/v1/price-requests/{id}/approve/"): (
        {SA, WA},
        lambda w, r: (f"/api/v1/price-requests/{_pending_request(w)}/approve/", {}, "json"),
    ),
    ("POST", "/api/v1/price-requests/{id}/reject/"): (
        {SA, WA},
        lambda w, r: (f"/api/v1/price-requests/{_pending_request(w)}/reject/", {"reason": "No"}, "json"),
    ),
    ("GET", "/api/v1/items/{id}/price-windows/"): (
        {SA, WA},
        lambda w, r: (f"/api/v1/items/{w['item'].pk}/price-windows/", None, "json"),
    ),
    ("POST", "/api/v1/items/{id}/price-windows/"): (
        {SA, WA},
        lambda w, r: (
            f"/api/v1/items/{w['item'].pk}/price-windows/",
            {
                "min_price": "10.00",
                "max_price": "20.00",
                "starts_on": __import__("inventory.pricing", fromlist=["x"]).accra_today().isoformat(),
                "ends_on": (__import__("inventory.pricing", fromlist=["x"]).accra_today()).isoformat(),
                "reason": "Matrix",
            },
            "json",
        ),
    ),
    ("DELETE", "/api/v1/items/{id}/price-windows/{window_id}/"): (
        {SA, WA},
        lambda w, r: (_window_url(w), None, "json"),
    ),
    # contract 1.8.0 (BST1.2)
    ("GET", "/api/v1/public/categories/"): (
        EVERYONE,
        lambda w, r: ("/api/v1/public/categories/", None, "json"),
    ),
    ("GET", "/api/v1/public/branches/"): (EVERYONE, lambda w, r: ("/api/v1/public/branches/", None, "json")),
    ("GET", "/api/v1/public/items/{id}/"): (
        EVERYONE,
        lambda w, r: (f"/api/v1/public/items/{_published_item(w)}/", None, "json"),
    ),
    ("GET", "/api/v1/public/items/by-slug/{slug}/"): (
        EVERYONE,
        lambda w, r: (f"/api/v1/public/items/by-slug/{_published_slug(w)}/", None, "json"),
    ),
    ("GET", "/api/v1/online-items/"): ({SA}, lambda w, r: ("/api/v1/online-items/", None, "json")),
    ("GET", "/api/v1/online-items/{id}/"): (
        {SA},
        lambda w, r: (f"/api/v1/online-items/{w['item'].pk}/", None, "json"),
    ),
    ("PATCH", "/api/v1/online-items/{id}/"): (
        {SA},
        lambda w, r: (f"/api/v1/online-items/{w['item'].pk}/", {"featured": True}, "json"),
    ),
    ("GET", "/api/v1/api-keys/"): ({SA}, lambda w, r: ("/api/v1/api-keys/", None, "json")),
    ("POST", "/api/v1/api-keys/"): ({SA}, lambda w, r: ("/api/v1/api-keys/", {"name": "Matrix"}, "json")),
    ("POST", "/api/v1/api-keys/{id}/revoke/"): (
        {SA},
        lambda w, r: (f"/api/v1/api-keys/{_live_key(w)}/revoke/", {}, "json"),
    ),
    # contract 1.11.0 (BST5.1)
    ("GET", "/api/v1/cms/blocks/"): (
        {SA},
        lambda w, r: ("/api/v1/cms/blocks/", None, "json"),
    ),
    ("POST", "/api/v1/cms/blocks/"): (
        {SA},
        lambda w, r: ("/api/v1/cms/blocks/", {"kind": "banner", "title": f"Matrix {r}"}, "json"),
    ),
    ("GET", "/api/v1/cms/blocks/{id}/"): (
        {SA},
        lambda w, r: (f"/api/v1/cms/blocks/{_cms_block()}/", None, "json"),
    ),
    ("PATCH", "/api/v1/cms/blocks/{id}/"): (
        {SA},
        lambda w, r: (f"/api/v1/cms/blocks/{_cms_block()}/", {"version": 1, "title": "Matrix edit"}, "json"),
    ),
    ("POST", "/api/v1/cms/blocks/{id}/publish/"): (
        {SA},
        lambda w, r: (f"/api/v1/cms/blocks/{_cms_block()}/publish/", {}, "json"),
    ),
    ("POST", "/api/v1/cms/blocks/{id}/unpublish/"): (
        {SA},
        lambda w, r: (f"/api/v1/cms/blocks/{_cms_block(published=True)}/unpublish/", {}, "json"),
    ),
    ("POST", "/api/v1/cms/blocks/{id}/image/"): (
        {SA},
        lambda w, r: (
            f"/api/v1/cms/blocks/{_cms_block()}/image/",
            {"image": png(), "alt_text": "Matrix"},
            "multipart",
        ),
    ),
    ("PATCH", "/api/v1/cms/blocks/{id}/image/"): (
        {SA},
        lambda w, r: (
            f"/api/v1/cms/blocks/{_cms_block(image=True)}/image/",
            {"alt_text": "Matrix alt"},
            "json",
        ),
    ),
    ("DELETE", "/api/v1/cms/blocks/{id}/image/"): (
        {SA},
        lambda w, r: (f"/api/v1/cms/blocks/{_cms_block(image=True)}/image/", None, "json"),
    ),
    ("POST", "/api/v1/cms/blocks/{id}/rollback/"): (
        {SA},
        lambda w, r: (f"/api/v1/cms/blocks/{_cms_block(edited=True)}/rollback/", {}, "json"),
    ),
    ("POST", "/api/v1/cms/blocks/{id}/preview-link/"): (
        {SA},
        lambda w, r: (f"/api/v1/cms/blocks/{_cms_block()}/preview-link/", {}, "json"),
    ),
    ("GET", "/api/v1/cms/blocks/{id}/revisions/"): (
        {SA},
        lambda w, r: (f"/api/v1/cms/blocks/{_cms_block()}/revisions/", None, "json"),
    ),
    ("GET", "/api/v1/public/content/"): (
        EVERYONE,
        lambda w, r: ("/api/v1/public/content/", None, "json"),
    ),
    ("GET", "/api/v1/public/pages/{slug}/"): (
        EVERYONE,
        lambda w, r: (f"/api/v1/public/pages/{_cms_page()}/", None, "json"),
    ),
    ("GET", "/api/v1/public/preview/{token}/"): (
        EVERYONE,
        lambda w, r: (f"/api/v1/public/preview/{_cms_preview()}/", None, "json"),
    ),
    # contract 1.10.0 (BSV1.3)
    ("GET", "/api/v1/service-jobs/"): (
        {SA, WA, BA, FS},
        lambda w, r: ("/api/v1/service-jobs/", None, "json"),
    ),
    ("POST", "/api/v1/service-jobs/"): (
        {SA, WA, BA, FS},
        lambda w, r: ("/api/v1/service-jobs/", _job_body(w, r), "json"),
    ),
    ("GET", "/api/v1/service-jobs/{id}/"): (
        {SA, WA, BA, FS},
        lambda w, r: (f"/api/v1/service-jobs/{_service_job(w)}/", None, "json"),
    ),
    ("PATCH", "/api/v1/service-jobs/{id}/"): (
        {SA, WA, BA, FS},
        lambda w, r: (
            f"/api/v1/service-jobs/{_service_job(w)}/",
            {"version": 1, "diagnosis": "Matrix"},
            "json",
        ),
    ),
    ("POST", "/api/v1/service-jobs/{id}/transition/"): (
        {SA, WA, BA, FS},
        lambda w, r: (
            f"/api/v1/service-jobs/{_service_job(w)}/transition/",
            {"target": "diagnosing", "version": 1},
            "json",
        ),
    ),
    # contract 1.9.0 (BSV1.2)
    ("GET", "/api/v1/service-customers/"): (
        {SA, WA, BA, FS},
        lambda w, r: ("/api/v1/service-customers/", None, "json"),
    ),
    ("POST", "/api/v1/service-customers/"): (
        {SA, WA, BA, FS},
        lambda w, r: (
            "/api/v1/service-customers/",
            {
                "name": "Matrix Customer",
                "phone": "0244" + str({"sa": 1, "wa": 2, "ba": 3, "fs": 4}.get(r, 0)) + "00000",
            },
            "json",
        ),
    ),
    ("GET", "/api/v1/service-customers/{id}/"): (
        {SA, WA, BA, FS},
        lambda w, r: (f"/api/v1/service-customers/{w['customer']}/", None, "json"),
    ),
    ("PATCH", "/api/v1/service-customers/{id}/"): (
        {SA, WA, BA, FS},
        lambda w, r: (f"/api/v1/service-customers/{w['customer']}/", {"notes": "Matrix"}, "json"),
    ),
    ("GET", "/api/v1/service-types/"): (
        {SA, WA, BA, FS},
        lambda w, r: ("/api/v1/service-types/", None, "json"),
    ),
    ("POST", "/api/v1/service-types/"): (
        {SA, WA},
        lambda w, r: ("/api/v1/service-types/", {"name": f"Matrix type {r}"}, "json"),
    ),
    ("GET", "/api/v1/service-types/{id}/"): (
        {SA, WA, BA, FS},
        lambda w, r: (f"/api/v1/service-types/{_service_type()}/", None, "json"),
    ),
    ("PATCH", "/api/v1/service-types/{id}/"): (
        {SA, WA},
        lambda w, r: (f"/api/v1/service-types/{_service_type()}/", {"description": "Matrix"}, "json"),
    ),
    # contract 1.7.0 (BSV1.1)
    ("GET", "/api/v1/service-settings/"): (
        {SA, WA, BA, FS},
        lambda w, r: ("/api/v1/service-settings/", None, "json"),
    ),
    ("PATCH", "/api/v1/service-settings/"): (
        {SA},
        lambda w, r: ("/api/v1/service-settings/", {"quote_validity_days": 21}, "json"),
    ),
    ("GET", "/api/v1/items/{id}/images/"): (
        EVERYONE,
        lambda w, r: (f"/api/v1/items/{w['item'].pk}/images/", None, "json"),
    ),
    ("POST", "/api/v1/items/{id}/images/"): (
        {SA, WA},
        lambda w, r: (f"/api/v1/items/{w['item'].pk}/images/", {"image": png()}, "multipart"),
    ),
    ("PUT", "/api/v1/items/{id}/images/order/"): (
        {SA, WA},
        lambda w, r: (f"/api/v1/items/{w['item'].pk}/images/order/", {"ids": _two_images(w)}, "json"),
    ),
    ("PATCH", "/api/v1/items/{id}/images/{image_id}/"): (
        {SA, WA},
        lambda w, r: (
            f"/api/v1/items/{w['item'].pk}/images/{_two_images(w)[1]}/",
            {"is_hidden": True},
            "json",
        ),
    ),
    # contract 1.12.0 (BST1.3)
    ("GET", "/api/v1/store-settings/"): ({SA}, lambda w, r: ("/api/v1/store-settings/", None, "json")),
    ("PATCH", "/api/v1/store-settings/"): (
        {SA},
        lambda w, r: ("/api/v1/store-settings/", {"cash_max_open_orders": 3}, "json"),
    ),
    ("GET", "/api/v1/store-settings/branches/"): (
        {SA},
        lambda w, r: ("/api/v1/store-settings/branches/", None, "json"),
    ),
    ("GET", "/api/v1/store-settings/branches/{location_id}/"): (
        {SA},
        lambda w, r: (f"/api/v1/store-settings/branches/{w['a'].pk}/", None, "json"),
    ),
    ("PATCH", "/api/v1/store-settings/branches/{location_id}/"): (
        {SA},
        lambda w, r: (
            f"/api/v1/store-settings/branches/{w['a'].pk}/",
            {"opening_hours": [{"day": 0, "opens": "09:00", "closes": "18:00"}]},
            "json",
        ),
    ),
    # contract 1.13.0 (BSV1.4)
    ("GET", "/api/v1/service-jobs/{id}/quotes/"): (
        {SA, WA, BA, FS},
        lambda w, r: (f"/api/v1/service-jobs/{_quote_job(w, 'draft')}/quotes/", None, "json"),
    ),
    ("POST", "/api/v1/service-jobs/{id}/quotes/"): (
        {SA, WA, BA, FS},
        lambda w, r: (
            f"/api/v1/service-jobs/{_quote_job(w, None)}/quotes/",
            {
                "lines": [
                    {"line_type": "labour", "description": "Matrix", "quantity": 1, "unit_price": "10.00"}
                ]
            },
            "json",
        ),
    ),
    ("GET", "/api/v1/service-jobs/{id}/quotes/{revision}/"): (
        {SA, WA, BA, FS},
        lambda w, r: (f"/api/v1/service-jobs/{_quote_job(w, 'draft')}/quotes/1/", None, "json"),
    ),
    ("PATCH", "/api/v1/service-jobs/{id}/quotes/{revision}/"): (
        {SA, WA, BA, FS},
        lambda w, r: (
            f"/api/v1/service-jobs/{_quote_job(w, 'draft')}/quotes/1/",
            {"reason": "Matrix"},
            "json",
        ),
    ),
    ("POST", "/api/v1/service-jobs/{id}/quotes/{revision}/issue/"): (
        {SA, WA, BA, FS},
        lambda w, r: (f"/api/v1/service-jobs/{_quote_job(w, 'draft')}/quotes/1/issue/", {}, "json"),
    ),
    ("POST", "/api/v1/service-jobs/{id}/quotes/{revision}/approve/"): (
        {SA, WA, BA, FS},
        lambda w, r: (
            f"/api/v1/service-jobs/{_quote_job(w, 'issued', job_status='quoted')}/quotes/1/approve/",
            {"approved_by_name": "Matrix customer", "method": "phone"},
            "json",
        ),
    ),
    ("POST", "/api/v1/service-jobs/{id}/quotes/{revision}/decline/"): (
        {SA, WA, BA, FS},
        lambda w, r: (
            f"/api/v1/service-jobs/{_quote_job(w, 'issued', job_status='quoted')}/quotes/1/decline/",
            {"reason": "Matrix"},
            "json",
        ),
    ),
    # contract 1.14.0 (BSV1.6)
    ("GET", "/api/v1/service-jobs/{id}/parts/"): (
        {SA, WA, BA, FS},
        lambda w, r: (f"/api/v1/service-jobs/{_part_job(w)[0]}/parts/", None, "json"),
    ),
    ("POST", "/api/v1/service-jobs/{id}/parts/"): (
        {SA, WA, BA, FS},
        lambda w, r: (
            f"/api/v1/service-jobs/{_part_job(w)[0]}/parts/",
            {"item_id": _part_job(w)[2], "quantity": 1},
            "json",
        ),
    ),
    ("POST", "/api/v1/service-jobs/{id}/parts/{part_id}/return/"): (
        {SA, WA, BA, FS},
        lambda w, r: (
            "/api/v1/service-jobs/{}/parts/{}/return/".format(*_part_job(w)[:2]),
            {"quantity": 1},
            "json",
        ),
    ),
    ("POST", "/api/v1/service-jobs/{id}/parts/{part_id}/write-off/"): (
        {SA, WA, BA},
        lambda w, r: (
            "/api/v1/service-jobs/{}/parts/{}/write-off/".format(*_part_job(w)[:2]),
            {"reason": "Matrix"},
            "json",
        ),
    ),
    # contract 1.15.0 (BSV1.7)
    ("GET", "/api/v1/service-jobs/{id}/events/"): (
        {SA, WA, BA},
        lambda w, r: (f"/api/v1/service-jobs/{_service_job(w)}/events/", None, "json"),
    ),
    # contract 1.17.0 (BSV1.5)
    ("GET", "/api/v1/service-jobs/{id}/payments/"): (
        {SA, WA, BA, FS},
        lambda w, r: (f"/api/v1/service-jobs/{_paid_job(w)[0]}/payments/", None, "json"),
    ),
    ("POST", "/api/v1/service-jobs/{id}/payments/"): (
        {SA, WA, BA, FS},
        lambda w, r: (
            f"/api/v1/service-jobs/{_paid_job(w)[0]}/payments/",
            {"kind": "deposit", "payment_method": "cash", "amount": "1.00"},
            "json",
        ),
    ),
    ("POST", "/api/v1/service-jobs/{id}/payments/{payment_id}/reverse/"): (
        {SA, WA, BA},
        lambda w, r: (
            "/api/v1/service-jobs/{}/payments/{}/reverse/".format(*_paid_job(w)),
            {"reason": "Matrix"},
            "json",
        ),
    ),
    ("GET", "/api/v1/service-jobs/{id}/payments/{payment_id}/receipt/"): (
        {SA, WA, BA, FS},
        lambda w, r: ("/api/v1/service-jobs/{}/payments/{}/receipt/".format(*_paid_job(w)), None, "json"),
    ),
    ("GET", "/api/v1/service-jobs/{id}/intake-receipt/"): (
        {SA, WA, BA, FS},
        lambda w, r: (f"/api/v1/service-jobs/{_service_job(w)}/intake-receipt/", None, "json"),
    ),
}
# login is exercised by its own test (it needs the user's login id, and cannot be run while logged in)
LOGIN = ("POST", "/api/v1/auth/login/")
ROLES = ["sa", "wa", "ba", "fs", "cw"]


@pytest.fixture(autouse=True)
def _media(settings: Any, tmp_path: Path) -> None:
    settings.MEDIA_ROOT = tmp_path


@pytest.fixture
def w(users: dict[str, Any], locations: dict[str, Any], make_user: Callable[..., Any]) -> dict[str, Any]:
    """One world: an Active item with stock and a price, a receipt, an in-transit dispatch, a short dispatch
    with an open shortfall, one completed sale at branch A, and a user to administer."""
    from tests.conftest import PASSWORD

    item = Item.objects.create(
        sku="SKU-MX",
        name="Matrix item",
        category=factories.category("Laptop"),
        status=ItemStatus.ACTIVE,
    )
    ItemPrice.objects.create(item=item, min_price=Decimal("3500.00"), max_price=Decimal("3500.00"))
    wh, a = locations["wh"], locations["a"]
    sa = client_as(users["sa"])
    assert (
        sa.put(
            "/api/v1/working-branch/",
            {"branch_id": a.pk},
            format="json",
            HTTP_IDEMPOTENCY_KEY=str(uuid.uuid4()),
        ).status_code
        == 200
    )

    def post(url: str, data: dict[str, Any]) -> dict[str, Any]:
        response = sa.post(url, data, format="json", HTTP_IDEMPOTENCY_KEY=str(uuid.uuid4()))
        assert response.status_code in (200, 201), (url, response.content)
        return dict(response.json())

    grn = post(
        "/api/v1/goods-receipts/",
        {"supplier_name": "Acme", "lines": [{"item_id": item.pk, "quantity": 20, "unit_cost": "10.00"}]},
    )
    stock(a, item, 10)
    lines = [{"item_id": item.pk, "quantity": 2}]
    d1 = post("/api/v1/dispatches/", {"destination_id": a.pk, "lines": lines})
    d2 = post("/api/v1/dispatches/", {"destination_id": a.pk, "lines": lines})
    done = post(
        f"/api/v1/dispatches/{d2['id']}/receive/",
        {
            "decision": "approve_partial",
            "note": "One missing",
            "lines": [{"line_id": d2["lines"][0]["id"], "qty_received": 1, "qty_accepted": 1}],
        },
    )
    sale = post(
        "/api/v1/sales/",
        {
            "payment_method": "cash",
            "customer": {"name": "Ama Mensah", "phone": "0244123456"},
            "lines": [{"item_id": item.pk, "quantity": 1}],
        },
    )
    return {
        "item": item,
        "wh": wh,
        "a": a,
        "b": locations["b"],
        "users": users,
        "target": make_user("front_staff"),
        "grn": grn["id"],
        "d1": d1["id"],
        "d1_line": d1["lines"][0]["id"],
        "short_line": done["lines"][0]["id"],
        "sale": sale["id"],
        "receipt": sale["receipt_number"],
        "customer": sale["customer"]["id"],
        "password": PASSWORD,
    }


def client_for(role: str, w: dict[str, Any]) -> APIClient:
    client = client_as(w["users"][role])
    if role in (SA, FS):  # Front Staff must pick a branch; SA picks one so sales and waiting have a context
        r = client.put(
            "/api/v1/working-branch/",
            {"branch_id": w["a"].pk},
            format="json",
            HTTP_IDEMPOTENCY_KEY=str(uuid.uuid4()),
        )
        assert r.status_code == 200, r.content
    return client


def send(client: APIClient, method: str, built: Built, key: str | bool | None = True) -> Any:
    url, payload, fmt = built
    if method == "GET":
        return client.get(url, payload)
    extra = {} if key is False else {"HTTP_IDEMPOTENCY_KEY": str(uuid.uuid4()) if key is True else str(key)}
    return getattr(client, method.lower())(url, payload, format=fmt, **extra)


def test_the_table_covers_every_operation_in_the_contract() -> None:
    # The customer endpoints (`/shop/...`, BST2.1 and BST2.2) use a customer token, not a staff session:
    # they have their own matrix in tests/test_bst2_shop_matrix.py, which checks they are all covered.
    spec_ops = {
        (m.upper(), p)
        for p, item in SPEC["paths"].items()
        if not p.startswith("/api/v1/shop/")
        for m in item
        if m in WRITE | {"get"}
    }
    assert spec_ops == set(OPS)


CASES = [(op, role) for op in OPS if op != LOGIN for role in ROLES]


@pytest.mark.parametrize(("op", "role"), CASES, ids=[f"{m} {p} {r}" for (m, p), r in CASES])
def test_operation_per_role(op: tuple[str, str], role: str, w: dict[str, Any]) -> None:
    allowed, build = OPS[op]
    client = client_for(role, w)
    response = send(client, op[0], build(w, role))
    assert response.status_code < 500, (op, role, response.content)
    if role in allowed:
        assert 200 <= response.status_code < 300, (op, role, response.status_code, response.content)
    else:
        assert response.status_code == 403, (op, role, response.status_code, response.content)
        assert response.json()["code"] in ("permission_denied", "wrong_branch")
    anonymous = send(APIClient(), op[0], build(w, role), key=True)
    if op[1] not in (
        "/health/",
        "/api/v1/auth/csrf/",
        "/api/v1/public/items/",
        "/api/v1/public/items/{id}/",
        "/api/v1/public/items/by-slug/{slug}/",
        "/api/v1/public/categories/",
        "/api/v1/public/branches/",
        "/api/v1/public/content/",
        "/api/v1/public/pages/{slug}/",
        "/api/v1/public/preview/{token}/",
        "/api/v1/public/receipts/{token}/",
        "/api/v1/public/receipts/{token}/pdf/",
    ):
        assert anonymous.status_code in (401, 403), (op, anonymous.status_code)  # CSRF refusal is also a 403


def test_public_operations_work_without_logging_in() -> None:
    assert APIClient().get("/health/").status_code == 200
    assert APIClient().get("/api/v1/auth/csrf/").status_code == 200
    assert APIClient().get("/api/v1/public/items/").status_code == 200  # B14.17


@pytest.mark.parametrize("role", ROLES)
def test_login_for_every_role(role: str, w: dict[str, Any]) -> None:
    client = APIClient()
    token = client.get("/api/v1/auth/csrf/").json()["csrf_token"]
    user = w["users"][role]
    ok = client.post(
        "/api/v1/auth/login/",
        {"login_id": user.login_id, "password": w["password"]},
        format="json",
        HTTP_X_CSRFTOKEN=token,
    )
    assert ok.status_code == 200 and ok.json()["user"]["login_id"] == user.login_id
    bad = APIClient().post(
        "/api/v1/auth/login/", {"login_id": user.login_id, "password": "wrong-password-1"}, format="json"
    )
    assert 400 <= bad.status_code < 500


WRITES = [
    (op, built) for op, built in OPS.items() if op[0] in {m.upper() for m in WRITE} and op not in NO_KEY
]


@pytest.mark.parametrize(("op", "spec"), WRITES, ids=[f"{m} {p}" for (m, p), _ in WRITES])
def test_every_write_needs_a_valid_idempotency_key(op: tuple[str, str], spec: Any, w: dict[str, Any]) -> None:
    allowed, build = spec
    role = sorted(allowed)[0]
    client = client_for(role, w)
    for key in (False, "not-a-uuid", ""):
        response = send(client, op[0], build(w, role), key=key)
        assert response.status_code == 400, (op, key, response.status_code, response.content)
        assert response.json()["code"] in (
            "validation_error",
            "idempotency_key_required",
            "bad_idempotency_key",
        ) or ("Idempotency" in str(response.json()))
    first = send(client, op[0], build(w, role), key="11111111-1111-4111-8111-111111111111")
    assert 200 <= first.status_code < 300, (op, first.status_code, first.content)
    again = send(client, op[0], build(w, role), key="11111111-1111-4111-8111-111111111111")
    assert again.status_code < 500  # a replay never crashes (the stored answer, or a documented 4xx)


@pytest.mark.parametrize(("op", "spec"), WRITES, ids=[f"{m} {p}" for (m, p), _ in WRITES])
def test_cors_preflight_for_every_write_path(op: tuple[str, str], spec: Any, settings: Any) -> None:
    origin = "http://localhost:5173"
    settings.CORS_ALLOWED_ORIGINS = [origin]
    path = re.sub(r"\{\w+\}", "1", op[1])
    response = APIClient().options(
        path,
        HTTP_ORIGIN=origin,
        HTTP_ACCESS_CONTROL_REQUEST_METHOD=op[0],
        HTTP_ACCESS_CONTROL_REQUEST_HEADERS="content-type,x-csrftoken,idempotency-key",
    )
    assert response.status_code == 200, (op, response.status_code)
    allowed = {h.strip() for h in response["Access-Control-Allow-Headers"].lower().split(",")}
    assert {"content-type", "x-csrftoken", "idempotency-key"} <= allowed
    assert response["Access-Control-Allow-Origin"] == origin
    assert response["Access-Control-Allow-Credentials"] == "true"
    assert op[0] in response["Access-Control-Allow-Methods"]


def test_front_staff_with_the_receive_stock_grant_still_cannot_receive(w: dict[str, Any]) -> None:
    """CR2 (D12, M11): the per-person grant is retired; Front Staff cannot approve or reject a receipt."""
    from roles.models import UserPermission

    UserPermission.objects.create(
        user=w["users"]["fs"], permission="receive_stock", granted_by=w["users"]["sa"]
    )
    client = client_for("fs", w)
    built = OPS[("POST", "/api/v1/dispatches/{id}/receive/")][1](w, "fs")
    assert send(client, "POST", built).status_code == 403


# ---- real responses against the published schemas (seed data included: nulls, empty lists) ----------


def _inline(node: Any) -> Any:
    """Resolve $refs in place and turn OpenAPI 3.0 `nullable` into a JSON Schema union."""
    if isinstance(node, list):
        return [_inline(n) for n in node]
    if not isinstance(node, dict):
        return node
    if "$ref" in node:
        target: Any = SPEC
        for part in node["$ref"].removeprefix("#/").split("/"):
            target = target[part]
        return _inline(target)
    out = {k: _inline(v) for k, v in node.items() if k != "nullable"}
    if node.get("nullable"):
        out = {"anyOf": [out, {"type": "null"}]}
    return out


@pytest.fixture
def seeded(settings: Any) -> None:
    from django.core.management import call_command

    settings.DEBUG = True
    settings.DEV_SEED_PASSWORDS = {
        "SA": "seed-pass-sa-1",
        "WA": "seed-pass-wa-1",
        "BA": "seed-pass-ba-1",
        "FS": "seed-pass-fs-1",
    }
    call_command("seed_dev", stdout=io.StringIO())


GETS = [(op, role) for (op, (allowed, _)) in OPS.items() if op[0] == "GET" for role in sorted(allowed)]


@pytest.mark.parametrize(("op", "role"), GETS, ids=[f"{m} {p} {r}" for (m, p), r in GETS])
def test_get_responses_match_the_published_schema(
    op: tuple[str, str], role: str, w: dict[str, Any], seeded: None
) -> None:
    import jsonschema  # type: ignore[import-untyped]

    content = SPEC["paths"][op[1]]["get"]["responses"]["200"].get("content", {})
    if "application/json" not in content:
        pytest.skip("not JSON")
    client = client_for(role, w)
    response = send(client, "GET", OPS[op][1](w, role))
    assert response.status_code == 200, (op, role, response.content)
    schema = _inline(content["application/json"]["schema"])
    jsonschema.validate(response.json(), schema)
    if op[1] == "/api/v1/items/":  # real data: seeded items have a null subtype or image
        assert response.json()["results"]

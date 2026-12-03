"""B12.9 (CR6, CR8): the branch price override endpoints and the role-aware item readers."""

import uuid
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from threading import Barrier
from typing import Any

import pytest
from django.db import connection

from audit.models import AuditEvent
from inventory.models import BranchPrice, Brand, Item, ItemPrice
from tests import factories
from tests.api import call, client_as

pytestmark = pytest.mark.django_db
D = Decimal
ALLOWED = ("sa", "wa")
REFUSED = ("ba", "fs", "cw")


@pytest.fixture
def item(locations: dict[str, Any]) -> Item:
    row = Item.objects.create(
        sku="SKU-OVA",
        name="Override API item",
        category=factories.category("Laptop"),
        brand=Brand.objects.create(name="Dell"),
        status="active",
    )
    ItemPrice.objects.create(item=row, min_price=D("80.00"), max_price=D("100.00"))
    return row


def url(item: Item, branch: Any = None) -> str:
    base = f"/api/v1/items/{item.pk}/price-overrides/"
    return base if branch is None else f"{base}{branch.pk}/"


def payload(locations: dict[str, Any], **over: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "branch_ids": [locations["a"].pk],
        "min_price": "85.00",
        "max_price": "120.00",
        "reason": "Local market",
    }
    data.update(over)
    return data


# ---- permission matrix ----------------------------------------------------------------------------------


@pytest.mark.parametrize("role", ALLOWED)
def test_sa_and_wa_can_set_read_and_remove(
    role: str, item: Item, users: dict[str, Any], locations: dict[str, Any]
) -> None:
    client = client_as(users[role])
    put = call(client, "PUT", url(item), payload(locations))
    assert put.status_code == 200, put.content
    assert put.json() == [
        {
            "branch_id": locations["a"].pk,
            "branch_name": "Branch A",
            "min_price": "85.00",
            "max_price": "120.00",
            "reason": "Local market",
            "updated_at": put.json()[0]["updated_at"],
        }
    ]
    assert [r["branch_id"] for r in call(client, "GET", url(item)).json()] == [locations["a"].pk]
    assert call(client, "DELETE", url(item, locations["a"])).status_code == 204
    assert call(client, "GET", url(item)).json() == []


@pytest.mark.parametrize("role", REFUSED)
def test_other_roles_are_refused_everywhere_and_nothing_changes(
    role: str, item: Item, users: dict[str, Any], locations: dict[str, Any]
) -> None:
    client = client_as(users[role])
    assert call(client, "GET", url(item)).status_code == 403
    assert call(client, "PUT", url(item), payload(locations)).status_code == 403
    assert call(client, "DELETE", url(item, locations["a"])).status_code == 403
    assert not BranchPrice.objects.exists()


def test_anonymous_is_401(item: Item, locations: dict[str, Any]) -> None:
    from rest_framework.test import APIClient

    assert APIClient().get(url(item)).status_code == 401


def test_removal_by_a_refused_role_leaves_the_override(
    item: Item, users: dict[str, Any], locations: dict[str, Any]
) -> None:
    call(client_as(users["sa"]), "PUT", url(item), payload(locations))
    assert call(client_as(users["ba"]), "DELETE", url(item, locations["a"])).status_code == 403
    assert BranchPrice.objects.count() == 1


# ---- bad input -> the standard error --------------------------------------------------------------------


@pytest.mark.parametrize(
    ("over", "field"),
    [
        ({"reason": ""}, "reason"),
        ({"reason": "   "}, "reason"),
        ({"reason": "x" * 201}, "reason"),
        ({"branch_ids": []}, "branch_ids"),
        ({"branch_ids": "a"}, "branch_ids"),
        ({"min_price": "0.00"}, "min_price"),
        ({"min_price": "130.00"}, "min_price"),
        ({"min_price": "abc"}, "min_price"),
        ({"min_price": "85.123"}, "min_price"),
        ({"max_price": None, "min_price": "5.00"}, "max_price"),
    ],
)
def test_bad_input_is_a_400_naming_the_field(
    over: dict[str, Any], field: str, item: Item, users: dict[str, Any], locations: dict[str, Any]
) -> None:
    response = call(client_as(users["sa"]), "PUT", url(item), payload(locations, **over))
    assert response.status_code == 400, response.content
    assert field in [e.get("field") for e in response.json()["errors"]]
    assert not BranchPrice.objects.exists()


def test_a_warehouse_a_duplicate_or_an_unknown_branch_is_refused_and_nothing_is_saved(
    item: Item, users: dict[str, Any], locations: dict[str, Any]
) -> None:
    client = client_as(users["sa"])
    for ids in ([locations["wh"].pk], [locations["a"].pk, locations["a"].pk], [locations["a"].pk, 99999]):
        response = call(client, "PUT", url(item), payload(locations, branch_ids=ids))
        assert response.status_code == 400, ids
    assert not BranchPrice.objects.exists()


def test_unknown_item_is_404_and_a_branch_without_override_is_404(
    item: Item, users: dict[str, Any], locations: dict[str, Any]
) -> None:
    client = client_as(users["sa"])
    assert call(client, "PUT", "/api/v1/items/99999/price-overrides/", payload(locations)).status_code == 404
    assert call(client, "GET", "/api/v1/items/99999/price-overrides/").status_code == 404
    assert call(client, "DELETE", url(item, locations["b"])).status_code == 404


def test_the_idempotency_key_is_required_and_a_replay_changes_nothing(
    item: Item, users: dict[str, Any], locations: dict[str, Any]
) -> None:
    client = client_as(users["sa"])
    assert call(client, "PUT", url(item), payload(locations), key=False).status_code == 400
    key = uuid.uuid4()
    first = call(client, "PUT", url(item), payload(locations), key=key)
    again = call(client, "PUT", url(item), payload(locations), key=key)
    assert (first.status_code, again.status_code) == (200, 200)
    assert AuditEvent.objects.filter(action="price_override_set").count() == 1
    other = call(client, "PUT", url(item), payload(locations, reason="Different"), key=key)
    assert other.status_code == 409


# ---- workflow: bulk, prefill, update, remove, audit -----------------------------------------------------


def test_bulk_set_without_a_range_prefills_from_the_base(
    item: Item, users: dict[str, Any], locations: dict[str, Any]
) -> None:
    body = {"branch_ids": [locations["b"].pk, locations["a"].pk], "reason": "Promo"}
    response = call(client_as(users["wa"]), "PUT", url(item), body)
    assert response.status_code == 200, response.content
    assert [(r["branch_name"], r["min_price"], r["max_price"]) for r in response.json()] == [
        ("Branch A", "80.00", "100.00"),
        ("Branch B", "80.00", "100.00"),
    ]


def test_setting_again_updates_and_audits_before_and_after(
    item: Item, users: dict[str, Any], locations: dict[str, Any]
) -> None:
    client = client_as(users["sa"])
    call(client, "PUT", url(item), payload(locations))
    call(client, "PUT", url(item), payload(locations, min_price="90.00", max_price="130.00", reason="Again"))
    assert BranchPrice.objects.count() == 1
    event = AuditEvent.objects.filter(action="price_override_set").order_by("-id").first()
    assert event is not None
    assert event.before_values == {"min_price": "85.00", "max_price": "120.00"}
    assert event.after_values == {"min_price": "90.00", "max_price": "130.00", "reason": "Again"}
    assert event.location_id == locations["a"].pk


def test_removal_is_audited_with_its_reason(
    item: Item, users: dict[str, Any], locations: dict[str, Any]
) -> None:
    client = client_as(users["sa"])
    call(client, "PUT", url(item), payload(locations))
    assert call(client, "DELETE", url(item, locations["a"]) + "?reason=Back+to+base").status_code == 204
    event = AuditEvent.objects.get(action="price_override_removed")
    assert event.after_values == {"reason": "Back to base"}
    assert event.before_values == {"min_price": "85.00", "max_price": "120.00"}
    assert call(client, "DELETE", url(item, locations["a"]) + "?reason=" + "x" * 201).status_code == 400


# ---- role-aware readers: BA and FS see their working branch effective price ----------------------------


def test_ba_reads_the_effective_range_of_its_branch_and_no_cost(
    item: Item, users: dict[str, Any], locations: dict[str, Any]
) -> None:
    call(client_as(users["sa"]), "PUT", url(item), payload(locations))  # branch A: 85 to 120
    ba = client_as(users["ba"])  # branch A
    for path in ("/api/v1/items/", f"/api/v1/items/{item.pk}/"):
        got = call(ba, "GET", path).json()
        row = got["results"][0] if "results" in got else got
        assert row["max_price"] == "120.00" and row["selling_price"] == "120.00", path
        assert row["min_price"] == "85.00" and "average_cost" not in row  # M4: own branch's range, no cost


def test_fs_in_a_branch_without_override_sees_the_base_and_one_with_sees_the_override(
    item: Item, users: dict[str, Any], locations: dict[str, Any]
) -> None:
    call(client_as(users["sa"]), "PUT", url(item), payload(locations))
    fs = client_as(users["fs"])
    for branch, expected in (("b", "100.00"), ("a", "120.00")):
        assert (
            call(fs, "PUT", "/api/v1/working-branch/", {"branch_id": locations[branch].pk}).status_code == 200
        )
        assert call(fs, "GET", f"/api/v1/items/{item.pk}/").json()["max_price"] == expected


def test_sa_and_wa_item_reads_keep_the_base_range_and_the_list_costs_no_extra_query_per_item(
    item: Item,
    users: dict[str, Any],
    locations: dict[str, Any],
    django_assert_max_num_queries: Any,
) -> None:
    call(client_as(users["sa"]), "PUT", url(item), payload(locations))
    assert call(client_as(users["wa"]), "GET", f"/api/v1/items/{item.pk}/").json()["max_price"] == "100.00"
    for n in range(5):
        row = Item.objects.create(
            sku=f"SKU-X{n}", name=f"X{n}", category=item.category, brand=item.brand, status="active"
        )
        ItemPrice.objects.create(item=row, min_price=D("1.00"), max_price=D("2.00"))
    ba = client_as(users["ba"])
    with django_assert_max_num_queries(25):
        assert call(ba, "GET", "/api/v1/items/").status_code == 200


# ---- concurrency: two bulk sets of the same item and branch leave exactly one row -----------------------


@pytest.mark.django_db(transaction=True)
def test_concurrent_sets_leave_one_row_per_item_and_branch(
    item: Item, users: dict[str, Any], locations: dict[str, Any]
) -> None:
    gate = Barrier(2)

    def go(role: str, high: str) -> int:
        client = client_as(users[role])
        gate.wait()
        try:
            return int(call(client, "PUT", url(item), payload(locations, max_price=high)).status_code)
        finally:
            connection.close()

    with ThreadPoolExecutor(2) as pool:
        codes = [f.result() for f in (pool.submit(go, "sa", "120.00"), pool.submit(go, "wa", "130.00"))]
    assert codes == [200, 200]
    assert BranchPrice.objects.count() == 1
    assert AuditEvent.objects.filter(action="price_override_set").count() == 2

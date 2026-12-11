"""B14.5 blocked out-of-range sale attempts and entered prices, B14.6 price change events, B14.7 another
branch's maximum in the branch availability (never a range) and transfers that never move a price."""

import re
from decimal import Decimal
from typing import Any

import pytest

from audit.models import AuditEvent
from inventory.models import BranchPrice, Item, ItemPrice
from sales.models import Sale
from stock_ledger.models import StockMovement
from tests import factories
from tests.api import call, client_as
from tests.test_b6_sales import bal, stock

SALES = "/api/v1/sales/"
ITEMS = "/api/v1/items/"
CUSTOMER = {"name": "Ama Mensah", "phone": "0244123456"}


@pytest.fixture
def item(locations: dict[str, Any]) -> Item:
    row = Item.objects.create(
        sku="SKU-AU", name="Audit item", category=factories.category("Laptop"), status="active"
    )
    ItemPrice.objects.create(item=row, min_price=Decimal("80.00"), max_price=Decimal("100.00"))
    stock(locations["a"], row, 10)
    stock(locations["b"], row, 10)
    return row


def at_branch(users: dict[str, Any], key: str, branch: Any) -> Any:
    client = client_as(users[key])
    if key in ("sa", "fs"):
        assert call(client, "PUT", "/api/v1/working-branch/", {"branch_id": branch.pk}).status_code == 200
    return client


def sell(client: Any, item: Item, price: str | None) -> Any:
    line: dict[str, Any] = {"item_id": item.pk, "quantity": 1}
    if price is not None:
        line["unit_price"] = price
    return call(client, "POST", SALES, {"payment_method": "cash", "customer": CUSTOMER, "lines": [line]})


# ---- B14.5 -------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("who", ["sa", "ba", "fs"])
@pytest.mark.parametrize("price", ["79.99", "100.01", "0.01"])
def test_a_blocked_price_is_logged_although_the_sale_is_400(
    who: str, price: str, users: dict[str, Any], locations: dict[str, Any], item: Item
) -> None:
    client = at_branch(users, who, locations["a"])
    response = sell(client, item, price)
    assert response.status_code == 400
    assert response.json()["errors"][0]["field"] == "lines[0].unit_price"
    # nothing was sold or moved, but the attempt is on record
    assert not Sale.objects.exists() and bal(locations["a"], item) == (10, 0)
    event = AuditEvent.objects.get(action="sale_price_blocked")
    assert event.actor_id == users[who].pk and event.location_id == locations["a"].pk
    assert event.target_type == "item" and event.target_ref == "SKU-AU"
    assert event.after_values == {
        "sku": "SKU-AU",
        "branch_id": locations["a"].pk,
        "entered_price": price,
        "list_price": "100.00",
    }
    assert "80.00" not in str(event.after_values) and "min" not in str(event.after_values).lower()
    assert "80.00" not in response.content.decode()  # the 400 reveals no bound either


def test_every_blocked_attempt_is_logged_and_a_retry_with_the_same_key_runs_again(
    users: dict[str, Any], locations: dict[str, Any], item: Item
) -> None:
    client = at_branch(users, "fs", locations["a"])
    for _ in range(3):
        assert sell(client, item, "10.00").status_code == 400
    assert AuditEvent.objects.filter(action="sale_price_blocked").count() == 3


def test_the_branch_override_decides_what_is_blocked(
    users: dict[str, Any], locations: dict[str, Any], item: Item
) -> None:
    BranchPrice.objects.create(
        item=item, location=locations["a"], min_price="90.00", max_price="95.00", reason="r"
    )
    client = at_branch(users, "ba", locations["a"])
    assert sell(client, item, "85.00").status_code == 400  # inside the base range, outside the override
    assert AuditEvent.objects.get(action="sale_price_blocked").after_values["list_price"] == "95.00"  # type: ignore[index]


def test_a_refusal_that_is_not_about_the_price_range_is_not_logged_as_one(
    users: dict[str, Any], locations: dict[str, Any], item: Item
) -> None:
    client = at_branch(users, "ba", locations["a"])
    ItemPrice.objects.filter(item=item).update(min_price=None)  # no minimum yet (B13.17)
    assert sell(client, item, None).status_code == 400
    assert not AuditEvent.objects.filter(action="sale_price_blocked").exists()


def test_every_sale_records_the_entered_price_against_the_list_price(
    users: dict[str, Any], locations: dict[str, Any], item: Item
) -> None:
    client = at_branch(users, "fs", locations["a"])
    assert sell(client, item, "85.50").status_code == 201
    assert sell(client, item, None).status_code == 201  # the default is the list price
    prices = [
        (e.after_values or {})["prices"]
        for e in AuditEvent.objects.filter(action="sale_recorded").order_by("id")
    ]
    assert prices == [
        [{"sku": "SKU-AU", "entered_price": "85.50", "list_price": "100.00"}],
        [{"sku": "SKU-AU", "entered_price": "100.00", "list_price": "100.00"}],
    ]
    assert not AuditEvent.objects.filter(action="sale_price_blocked").exists()


def test_the_blocked_attempt_is_in_the_scope_of_its_branch_admin_only(
    users: dict[str, Any], locations: dict[str, Any], item: Item, make_user: Any
) -> None:
    sell(at_branch(users, "fs", locations["a"]), item, "1.00")
    seen = call(client_as(users["ba"]), "GET", "/api/v1/activity-log/").json()["results"]
    assert "sale_price_blocked" in {r["action"] for r in seen}
    other = call(client_as(make_user("branch_admin", "b")), "GET", "/api/v1/activity-log/").json()["results"]
    assert "sale_price_blocked" not in {r["action"] for r in other}
    assert call(client_as(users["fs"]), "GET", "/api/v1/activity-log/").status_code == 403


# ---- B14.6 -------------------------------------------------------------------------------------------------


def test_base_range_changes_are_audited_with_old_and_new_values(users: dict[str, Any]) -> None:
    wa = client_as(users["wa"])
    cat = factories.category("Phone")
    made = call(
        wa,
        "POST",
        ITEMS,
        {
            "category_id": cat.pk,
            "dynamic_attributes": {"name": "N", "brand": "B"},
            "min_price": "10.00",
            "max_price": "20.00",
        },
    ).json()
    created = AuditEvent.objects.get(action="price_range_changed")
    assert created.actor_id == users["wa"].pk and created.target_ref == made["sku"]
    assert created.before_values is None
    assert created.after_values == {"scope": "base", "min_price": "10.00", "max_price": "20.00"}
    assert call(wa, "PATCH", f"{ITEMS}{made['id']}/", {"max_price": "25.00"}).status_code == 200
    changed = AuditEvent.objects.filter(action="price_range_changed").order_by("id").last()
    assert changed is not None
    assert changed.before_values == {"scope": "base", "min_price": "10.00", "max_price": "20.00"}
    assert changed.after_values == {"scope": "base", "min_price": "10.00", "max_price": "25.00"}


def test_no_price_event_when_the_price_did_not_change(users: dict[str, Any]) -> None:
    sa = client_as(users["sa"])
    cat = factories.category("Phone")
    plain = call(
        sa, "POST", ITEMS, {"category_id": cat.pk, "dynamic_attributes": {"name": "N", "brand": "B"}}
    ).json()  # no price at all
    assert not AuditEvent.objects.filter(action="price_range_changed").exists()
    priced = call(sa, "PATCH", f"{ITEMS}{plain['id']}/", {"min_price": "1.00", "max_price": "2.00"})
    assert priced.status_code == 200 and AuditEvent.objects.filter(action="price_range_changed").count() == 1
    same = call(sa, "PATCH", f"{ITEMS}{plain['id']}/", {"min_price": "1.00", "max_price": "2.00"})
    assert same.status_code == 200 and AuditEvent.objects.filter(action="price_range_changed").count() == 1
    call(sa, "PATCH", f"{ITEMS}{plain['id']}/", {"dynamic_attributes": {"name": "N", "brand": "B"}})
    assert AuditEvent.objects.filter(action="price_range_changed").count() == 1


def test_a_refused_price_write_leaves_no_event(users: dict[str, Any]) -> None:
    ba = client_as(users["ba"])
    cat = factories.category("Phone")
    assert (
        call(ba, "POST", ITEMS, {"category_id": cat.pk, "min_price": "1.00", "max_price": "2.00"}).status_code
        == 403
    )
    bad = call(
        client_as(users["sa"]),
        "POST",
        ITEMS,
        {"category_id": cat.pk, "min_price": "9.00", "max_price": "2.00"},
    )
    assert bad.status_code == 400 and not AuditEvent.objects.filter(action="price_range_changed").exists()


def test_branch_overrides_are_audited_with_branch_values_and_a_required_reason(
    users: dict[str, Any], locations: dict[str, Any], item: Item
) -> None:
    sa = client_as(users["sa"])
    url = f"{ITEMS}{item.pk}/price-overrides/"
    body = {"branch_ids": [locations["a"].pk], "min_price": "85.00", "max_price": "95.00"}
    for reason in (None, "", "   "):  # a reason is required
        refused = call(sa, "PUT", url, {**body, **({} if reason is None else {"reason": reason})})
        assert refused.status_code == 400 and "reason" in str(refused.json()["errors"])
    assert not AuditEvent.objects.filter(action="price_override_set").exists()
    assert call(sa, "PUT", url, {**body, "reason": "Local market"}).status_code == 200
    first = AuditEvent.objects.get(action="price_override_set")
    assert (
        first.actor_id == users["sa"].pk
        and first.location_id == locations["a"].pk
        and first.target_ref == "SKU-AU"
    )
    assert first.before_values is None
    assert first.after_values == {"min_price": "85.00", "max_price": "95.00", "reason": "Local market"}
    body = {**body, "max_price": "97.00", "reason": "Raised"}
    assert call(sa, "PUT", url, body).status_code == 200
    second = AuditEvent.objects.filter(action="price_override_set").order_by("id").last()
    assert second is not None and second.before_values == {"min_price": "85.00", "max_price": "95.00"}
    assert second.after_values["max_price"] == "97.00"  # type: ignore[index]
    assert call(sa, "DELETE", f"{url}{locations['a'].pk}/?reason=Back+to+base").status_code == 204
    removed = AuditEvent.objects.get(action="price_override_removed")
    assert removed.before_values == {"min_price": "85.00", "max_price": "97.00"}
    assert removed.after_values == {"reason": "Back to base"}


def test_price_events_are_visible_to_the_branch_admin_of_that_branch_only(
    users: dict[str, Any], locations: dict[str, Any], item: Item, make_user: Any
) -> None:
    sa = client_as(users["sa"])
    sa.put(
        f"{ITEMS}{item.pk}/price-overrides/",
        {"branch_ids": [locations["a"].pk], "min_price": "85.00", "max_price": "95.00", "reason": "r"},
        format="json",
        HTTP_IDEMPOTENCY_KEY="33333333-3333-4333-8333-333333333333",
    )
    mine = {
        r["action"] for r in call(client_as(users["ba"]), "GET", "/api/v1/activity-log/").json()["results"]
    }
    other = call(client_as(make_user("branch_admin", "b")), "GET", "/api/v1/activity-log/").json()["results"]
    assert "price_override_set" in mine and "price_override_set" not in {r["action"] for r in other}


# ---- B14.7 -------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("who", ["sa", "wa", "ba", "fs", "cw"])
def test_another_branchs_maximum_is_shown_never_its_range(
    who: str, users: dict[str, Any], locations: dict[str, Any], item: Item
) -> None:
    BranchPrice.objects.create(
        item=item, location=locations["b"], min_price="70.00", max_price="90.00", reason="r"
    )
    client = at_branch(users, who, locations["a"])
    rows = call(client, "GET", f"{ITEMS}{item.pk}/branch-availability/").json()
    by_name = {r["branch_name"]: r for r in rows}
    assert by_name["Branch B"]["max_price"] == "90.00"  # B's own maximum, not the base 100.00
    text = str(rows)
    assert "min" not in text and "70.00" not in text and "80.00" not in text
    assert all(
        set(r)
        == {"branch_id", "branch_name", "location_id", "location_name", "kind", "quantity", "max_price"}
        for r in rows
    )


def test_a_branch_without_an_override_shows_the_base_maximum_and_an_unpriced_item_null(
    users: dict[str, Any], locations: dict[str, Any], item: Item
) -> None:
    client = at_branch(users, "fs", locations["a"])
    assert {r["max_price"] for r in call(client, "GET", f"{ITEMS}{item.pk}/branch-availability/").json()} == {
        "100.00"
    }
    ItemPrice.objects.filter(item=item).delete()
    unpriced = call(client, "GET", f"{ITEMS}{item.pk}/branch-availability/").json()
    assert {r["max_price"] for r in unpriced} == {None}


def test_a_transfer_between_branches_never_changes_a_price(
    users: dict[str, Any], locations: dict[str, Any], item: Item
) -> None:
    BranchPrice.objects.create(
        item=item, location=locations["b"], min_price="70.00", max_price="90.00", reason="r"
    )
    before = (
        list(ItemPrice.objects.values_list("min_price", "max_price")),
        list(BranchPrice.objects.values_list("location_id", "min_price", "max_price")),
    )
    ba = client_as(users["ba"])
    made = call(
        ba,
        "POST",
        "/api/v1/transfers/",
        {
            "origin_id": locations["a"].pk,
            "destination_id": locations["b"].pk,
            "lines": [{"item_id": item.pk, "quantity": 2}],
        },
    )
    assert made.status_code == 201, made.content
    line = made.json()["lines"][0]
    assert StockMovement.objects.filter(movement_type="dispatch").exists()
    after = (
        list(ItemPrice.objects.values_list("min_price", "max_price")),
        list(BranchPrice.objects.values_list("location_id", "min_price", "max_price")),
    )
    assert after == before and line["qty_sent"] == 2
    assert re.fullmatch(
        r"\d+\.\d\d", call(client_as(users["sa"]), "GET", f"{ITEMS}{item.pk}/").json()["max_price"]
    )

# ruff: noqa: F811 (fixtures are imported by name and used as arguments)
"""B12.9 (CR6, CR8): branch price overrides and the single effective-price function.

Effective = the branch override if one exists, otherwise the base range. One override per item per branch,
a reason is required, several branches can be set in one all-or-nothing action, removing an override reverts
the branch, and a base change reaches every branch without an override.
"""

from decimal import Decimal
from typing import Any

import pytest
from django.db import IntegrityError, transaction

from audit.models import AuditEvent
from config.errors import ApiError
from inventory import pricing
from inventory.models import BranchPrice, Brand, Item, ItemPrice
from tests import factories
from tests.test_b6_sales import items, sell, shop, stock  # noqa: F401

pytestmark = pytest.mark.django_db
D = Decimal


@pytest.fixture
def item(locations: dict[str, Any]) -> Item:
    row = Item.objects.create(
        sku="SKU-OV",
        name="Override item",
        category=factories.category("Laptop"),
        brand=Brand.objects.create(name="Dell"),
        status="active",
    )
    ItemPrice.objects.create(item=row, min_price=D("80.00"), max_price=D("100.00"))
    return row


def rng(item_id: int, location: Any) -> tuple[Decimal | None, Decimal, str] | None:
    found = pricing.effective_range(item_id, location.pk if location else None)
    return None if found is None else (found.min_price, found.max_price, found.source)


def set_(
    actor: Any, item: Item, branches: list[Any], low: Any, high: Any, reason: str = "Local market"
) -> Any:
    return pricing.set_branch_overrides(None, actor, item.pk, [b.pk for b in branches], low, high, reason)


# ---- the effective-price function ------------------------------------------------------------------


def test_effective_is_the_base_range_when_there_is_no_override(item: Item, locations: dict[str, Any]) -> None:
    for key in ("a", "b", "wh"):
        assert rng(item.pk, locations[key]) == (D("80.00"), D("100.00"), "base")
    assert rng(item.pk, None) == (D("80.00"), D("100.00"), "base")


def test_effective_is_the_override_for_that_branch_only(
    item: Item, users: dict[str, Any], locations: dict[str, Any]
) -> None:
    set_(users["sa"], item, [locations["a"]], D("85.00"), D("120.00"))
    assert rng(item.pk, locations["a"]) == (D("85.00"), D("120.00"), "branch")
    assert rng(item.pk, locations["b"]) == (D("80.00"), D("100.00"), "base")
    assert rng(item.pk, None) == (D("80.00"), D("100.00"), "base")
    assert rng(item.pk, locations["wh"]) == (D("80.00"), D("100.00"), "base")  # a warehouse never has one


def test_an_item_without_any_range_has_no_effective_range(
    users: dict[str, Any], locations: dict[str, Any]
) -> None:
    bare = Item.objects.create(
        sku="SKU-BARE",
        name="Bare",
        category=factories.category("Laptop"),
        brand=Brand.objects.create(name="B"),
    )
    assert rng(bare.pk, locations["a"]) is None
    set_(users["wa"], bare, [locations["a"]], D("5.00"), D("6.00"))  # an override works without a base
    assert rng(bare.pk, locations["a"]) == (D("5.00"), D("6.00"), "branch")
    assert rng(bare.pk, locations["b"]) is None


def test_removing_an_override_reverts_the_branch_and_a_base_change_flows_to_the_others(
    item: Item, users: dict[str, Any], locations: dict[str, Any]
) -> None:
    set_(users["sa"], item, [locations["a"]], D("90.00"), D("110.00"))
    ItemPrice.objects.filter(item=item).update(min_price=D("70.00"), max_price=D("95.00"))  # base change
    assert rng(item.pk, locations["a"]) == (D("90.00"), D("110.00"), "branch")  # the override stands
    assert rng(item.pk, locations["b"]) == (D("70.00"), D("95.00"), "base")  # flows to B
    pricing.remove_branch_override(None, users["sa"], item.pk, locations["a"].pk)
    assert rng(item.pk, locations["a"]) == (D("70.00"), D("95.00"), "base")  # A reverts to the new base
    assert not BranchPrice.objects.exists()


def test_the_bulk_function_answers_many_items_in_one_query(
    item: Item, users: dict[str, Any], locations: dict[str, Any], django_assert_num_queries: Any
) -> None:
    other = Item.objects.create(sku="SKU-O2", name="O2", category=item.category, brand=item.brand)
    ItemPrice.objects.create(item=other, min_price=D("1.00"), max_price=D("2.00"))
    set_(users["sa"], other, [locations["a"]], D("1.50"), D("3.00"))
    with django_assert_num_queries(2):  # base ranges, overrides
        got = pricing.effective_ranges([item.pk, other.pk, 99999], locations["a"].pk)
    assert {k: (v.min_price, v.max_price, v.source) for k, v in got.items()} == {
        item.pk: (D("80.00"), D("100.00"), "base"),
        other.pk: (D("1.50"), D("3.00"), "branch"),
    }
    assert pricing.effective_ranges([], locations["a"].pk) == {}


# ---- set: one per item per branch, reason, bulk, validation ------------------------------------------


def test_setting_twice_updates_the_one_row(
    item: Item, users: dict[str, Any], locations: dict[str, Any]
) -> None:
    set_(users["sa"], item, [locations["a"]], D("85.00"), D("120.00"), "first")
    set_(users["wa"], item, [locations["a"]], D("86.00"), D("121.00"), "second")
    row = BranchPrice.objects.get()
    assert (row.min_price, row.max_price, row.reason) == (D("86.00"), D("121.00"), "second")
    assert row.created_by == users["sa"] and row.updated_by == users["wa"]
    with pytest.raises(IntegrityError), transaction.atomic():
        BranchPrice.objects.create(
            item=item, location=locations["a"], min_price=D("1.00"), max_price=D("2.00"), reason="dup"
        )


def test_several_branches_in_one_action_all_or_nothing(
    item: Item, users: dict[str, Any], locations: dict[str, Any]
) -> None:
    made = set_(users["sa"], item, [locations["a"], locations["b"]], D("85.00"), D("120.00"))
    assert {r.location_id for r in made} == {locations["a"].pk, locations["b"].pk}
    BranchPrice.objects.all().delete()
    events = AuditEvent.objects.filter(action="price_override_set").count()  # the audit trail is append-only
    for bad in (locations["wh"].pk, 99999):  # a warehouse and a missing id
        with pytest.raises(ApiError) as exc:
            pricing.set_branch_overrides(
                None, users["sa"], item.pk, [locations["a"].pk, bad], D("85.00"), D("120.00"), "r"
            )
        assert exc.value.status == 400 and exc.value.field == "branch_ids[1]"
        assert not BranchPrice.objects.exists()  # nothing of the good first branch was kept
        assert AuditEvent.objects.filter(action="price_override_set").count() == events
    locations["b"].is_active = False
    locations["b"].save()
    with pytest.raises(ApiError) as exc:
        set_(users["sa"], item, [locations["a"], locations["b"]], D("85.00"), D("120.00"))
    assert exc.value.field == "branch_ids[1]" and not BranchPrice.objects.exists()


def test_override_input_checks(item: Item, users: dict[str, Any], locations: dict[str, Any]) -> None:
    a = locations["a"]
    cases: list[tuple[list[int], Any, Any, str, str]] = [
        ([], D("1"), D("2"), "r", "branch_ids"),  # nobody chosen
        ([a.pk, a.pk], D("1"), D("2"), "r", "branch_ids[1]"),  # the same branch twice
        ([a.pk], D("1"), D("2"), "   ", "reason"),  # a reason is required
        ([a.pk], D("1"), D("2"), "x" * 201, "reason"),
        ([a.pk], D("0"), D("2"), "r", "min_price"),  # 0 < min
        ([a.pk], D("3"), D("2"), "r", "min_price"),  # min <= max
        ([a.pk], D("1.001"), D("2"), "r", "min_price"),  # 2 dp
        ([a.pk], D("1"), D("100000000000"), "r", "max_price"),  # fits the column
        ([a.pk], D("1"), None, "r", "max_price"),  # both or neither
        ([a.pk], None, D("2"), "r", "min_price"),
    ]
    for ids, low, high, reason, field in cases:
        with pytest.raises(ApiError) as exc:
            pricing.set_branch_overrides(None, users["sa"], item.pk, ids, low, high, reason)
        assert (exc.value.status, exc.value.field) == (400, field), (ids, low, high, reason)
    assert not BranchPrice.objects.exists()
    with pytest.raises(ApiError) as exc:
        pricing.set_branch_overrides(None, users["sa"], 99999, [a.pk], D("1"), D("2"), "r")
    assert exc.value.status == 404
    set_(users["sa"], item, [a], D("1.00"), D("1.00"))  # min == max is allowed
    assert rng(item.pk, a) == (D("1.00"), D("1.00"), "branch")


def test_the_override_is_prefilled_from_the_base_when_no_range_is_sent(
    item: Item, users: dict[str, Any], locations: dict[str, Any]
) -> None:
    pricing.set_branch_overrides(
        None, users["sa"], item.pk, [locations["a"].pk], None, None, "Same as base for now"
    )
    row = BranchPrice.objects.get()
    assert (row.min_price, row.max_price) == (D("80.00"), D("100.00"))
    bare = Item.objects.create(sku="SKU-B2", name="B2", category=item.category, brand=item.brand)
    with pytest.raises(ApiError) as exc:
        pricing.set_branch_overrides(None, users["sa"], bare.pk, [locations["a"].pk], None, None, "r")
    assert exc.value.status == 400 and exc.value.field == "min_price"


def test_the_database_refuses_an_illegal_override(item: Item, locations: dict[str, Any]) -> None:
    for low, high in (("0.00", "5.00"), ("6.00", "5.00")):
        with pytest.raises(IntegrityError), transaction.atomic():
            BranchPrice.objects.create(
                item=item, location=locations["a"], min_price=D(low), max_price=D(high), reason="r"
            )


# ---- permission and audit ----------------------------------------------------------------------------


@pytest.mark.parametrize("who", ["ba", "fs", "cw"])
def test_only_super_admin_and_warehouse_admin_set_or_remove_overrides(
    who: str, item: Item, users: dict[str, Any], locations: dict[str, Any]
) -> None:
    with pytest.raises(ApiError) as exc:
        set_(users[who], item, [locations["a"]], D("1.00"), D("2.00"))
    assert exc.value.status == 403 and exc.value.code == "permission_denied"
    set_(users["sa"], item, [locations["a"]], D("85.00"), D("120.00"))
    with pytest.raises(ApiError) as exc:
        pricing.remove_branch_override(None, users[who], item.pk, locations["a"].pk)
    assert exc.value.status == 403
    assert rng(item.pk, locations["a"]) == (D("85.00"), D("120.00"), "branch")  # untouched


def test_remove_needs_an_existing_override(
    item: Item, users: dict[str, Any], locations: dict[str, Any]
) -> None:
    with pytest.raises(ApiError) as exc:
        pricing.remove_branch_override(None, users["sa"], item.pk, locations["a"].pk)
    assert exc.value.status == 404
    with pytest.raises(ApiError) as exc:
        pricing.remove_branch_override(None, users["sa"], 99999, locations["a"].pk)
    assert exc.value.status == 404


def test_every_set_and_remove_is_audited_with_old_and_new_values_and_the_reason(
    item: Item, users: dict[str, Any], locations: dict[str, Any]
) -> None:
    set_(users["sa"], item, [locations["a"], locations["b"]], D("85.00"), D("120.00"), "Rainy season")
    set_(users["wa"], item, [locations["a"]], D("86.00"), D("121.00"), "Adjusted")
    pricing.remove_branch_override(None, users["sa"], item.pk, locations["b"].pk, "Back to base")
    events = list(AuditEvent.objects.filter(action__startswith="price_override").order_by("id"))
    assert [e.action for e in events] == [
        "price_override_set",
        "price_override_set",
        "price_override_set",
        "price_override_removed",
    ]
    first, _, update, removed = events
    assert first.target_ref == "SKU-OV" and first.location_id == locations["a"].pk
    assert first.before_values is None and first.after_values == {
        "min_price": "85.00",
        "max_price": "120.00",
        "reason": "Rainy season",
    }
    assert update.before_values == {"min_price": "85.00", "max_price": "120.00"}
    assert (update.after_values or {})["max_price"] == "121.00" and update.actor == users["wa"]
    assert removed.before_values == {"min_price": "85.00", "max_price": "120.00"}
    assert removed.after_values == {"reason": "Back to base"} and removed.location_id == locations["b"].pk


# ---- the sale uses the selling branch's effective maximum --------------------------------------------


def test_a_sale_is_priced_at_the_branch_override_maximum(
    shop: dict[str, Any], users: dict[str, Any], locations: dict[str, Any], items: dict[str, Item]
) -> None:
    ItemPrice.objects.filter(item=items["x"]).update(min_price=D("200.00"), max_price=D("250.50"))
    set_(users["sa"], items["x"], [locations["a"]], D("210.00"), D("300.00"))
    at_a = sell(shop["ba"], [(items["x"], 1)]).json()
    assert at_a["lines"][0]["unit_price"] == "300.00" and at_a["total"] == "300.00"
    pricing.remove_branch_override(None, users["sa"], items["x"].pk, locations["a"].pk)
    again = sell(shop["ba"], [(items["x"], 1)]).json()
    assert again["lines"][0]["unit_price"] == "250.50"  # reverts to the base maximum


# ---- concurrency ------------------------------------------------------------------------------------------


@pytest.mark.django_db(transaction=True)
def test_two_simultaneous_sets_for_one_item_and_branch_leave_one_consistent_row(
    item: Item, users: dict[str, Any], locations: dict[str, Any]
) -> None:
    """The item row lock serialises writers: both succeed, one override row remains, both are audited."""
    import threading

    from django.db import connection

    errors: list[Exception] = []

    def writer(low: str, high: str, who: str) -> None:
        try:
            set_(users[who], item, [locations["a"]], D(low), D(high), f"by {who}")
        except Exception as exc:  # collected and asserted below
            errors.append(exc)
        finally:
            connection.close()

    threads = [
        threading.Thread(target=writer, args=("85.00", "120.00", "sa")),
        threading.Thread(target=writer, args=("90.00", "130.00", "wa")),
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    row = BranchPrice.objects.get()  # exactly one row for the item and branch
    assert (row.min_price, row.max_price) in {(D("85.00"), D("120.00")), (D("90.00"), D("130.00"))}
    assert AuditEvent.objects.filter(action="price_override_set").count() == 2

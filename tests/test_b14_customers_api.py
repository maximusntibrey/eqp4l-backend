"""B14.18 and B14.19: Customer list, detail, edit, and sales history with summary."""

from decimal import Decimal
from typing import Any

import pytest

from customers.models import Customer
from inventory.models import Item, ItemPrice
from tests import factories
from tests.api import call, client_as
from tests.test_b6_sales import stock

pytestmark = pytest.mark.django_db


@pytest.fixture
def setup_customer_data(users: dict[str, Any], locations: dict[str, Any]) -> dict[str, Any]:
    cat = factories.category("Laptop")
    item = Item.objects.create(sku="SKU-CUST", category=cat, status="active")
    ItemPrice.objects.create(item=item, min_price=Decimal("100.00"), max_price=Decimal("1000.00"))
    stock(locations["a"], item, 10)
    stock(locations["b"], item, 10)

    customer1 = Customer.objects.create(phone="+233241111111", name="Kofi Mensah", email="kofi@example.com")
    customer2 = Customer.objects.create(phone="+233242222222", name="Ama Serwaa", email="ama@example.com")

    # Make sale for customer1 at branch a using BA
    ba_a = client_as(users["ba"])
    res = call(
        ba_a,
        "POST",
        "/api/v1/sales/",
        {
            "payment_method": "cash",
            "customer": {"name": "Kofi Mensah", "phone": "0241111111"},
            "lines": [{"item_id": item.pk, "quantity": 2}],
        },
    )
    assert res.status_code == 201, res.content

    return {"item": item, "customer1": customer1, "customer2": customer2}


def test_customer_list_role_scoping(users: dict[str, Any], setup_customer_data: dict[str, Any]) -> None:
    sa = client_as(users["sa"])
    res_sa = call(sa, "GET", "/api/v1/customers/")
    assert res_sa.status_code == 200
    assert res_sa.json()["count"] == 2

    ba = client_as(users["ba"])
    res_ba = call(ba, "GET", "/api/v1/customers/")
    assert res_ba.status_code == 200
    results = res_ba.json()["results"]
    assert len(results) == 1
    assert results[0]["phone"] == "+233241111111"


def test_customer_search(users: dict[str, Any], setup_customer_data: dict[str, Any]) -> None:
    sa = client_as(users["sa"])
    res = call(sa, "GET", "/api/v1/customers/?search=Ama")
    assert res.status_code == 200
    assert res.json()["count"] == 1
    assert res.json()["results"][0]["name"] == "Ama Serwaa"


def test_customer_edit(users: dict[str, Any], setup_customer_data: dict[str, Any]) -> None:
    c1 = setup_customer_data["customer1"]
    sa = client_as(users["sa"])
    res = call(
        sa,
        "PATCH",
        f"/api/v1/customers/{c1.pk}/",
        {"name": "Kofi Updated", "email": "new@example.com"},
    )
    assert res.status_code == 200
    assert res.json()["name"] == "Kofi Updated"

    ba = client_as(users["ba"])
    res_ba = call(ba, "PATCH", f"/api/v1/customers/{c1.pk}/", {"name": "Unauthorized Update"})
    assert res_ba.status_code == 403


def test_customer_sales_history_and_summary(
    users: dict[str, Any], setup_customer_data: dict[str, Any]
) -> None:
    c1 = setup_customer_data["customer1"]
    sa = client_as(users["sa"])
    res = call(sa, "GET", f"/api/v1/customers/{c1.pk}/sales/")
    assert res.status_code == 200, res.content
    data = res.json()
    assert data["customer"]["id"] == c1.pk
    assert data["summary"]["sales_count"] == 1
    assert data["summary"]["lifetime_spend"] == "2000.00"
    assert len(data["sales"]) == 1
    assert data["sales"][0]["total"] == "2000.00"


CUSTOMERS = "/api/v1/customers/"


def sell_to(client: Any, item: Item, phone: str, name: str, qty: int = 1, price: str | None = None) -> Any:
    line: dict[str, Any] = {"item_id": item.pk, "quantity": qty}
    if price:
        line["unit_price"] = price
    res = call(
        client,
        "POST",
        "/api/v1/sales/",
        {"payment_method": "cash", "customer": {"name": name, "phone": phone}, "lines": [line]},
    )
    assert res.status_code == 201, res.content
    return res.json()


def fs_at(users: dict[str, Any], branch: Any) -> Any:
    fs = client_as(users["fs"])
    assert call(fs, "PUT", "/api/v1/working-branch/", {"branch_id": branch.pk}).status_code == 200
    return fs


@pytest.mark.parametrize("path", ["", "{id}/", "{id}/sales/"])
def test_central_warehouse_is_refused_on_every_customer_read(
    path: str, users: dict[str, Any], setup_customer_data: dict[str, Any]
) -> None:
    cw = client_as(users["cw"])
    url = CUSTOMERS + path.format(id=setup_customer_data["customer1"].pk)
    assert call(cw, "GET", url).status_code == 403
    if "sales" not in path:
        assert (
            call(
                cw, "PATCH", CUSTOMERS + f"{setup_customer_data['customer1'].pk}/", {"name": "x"}
            ).status_code
            == 403
        )


def test_wa_sees_all_and_may_edit(users: dict[str, Any], setup_customer_data: dict[str, Any]) -> None:
    wa = client_as(users["wa"])
    assert call(wa, "GET", CUSTOMERS).json()["count"] == 2
    c2 = setup_customer_data["customer2"]
    assert call(wa, "GET", f"{CUSTOMERS}{c2.pk}/").status_code == 200
    assert call(wa, "PATCH", f"{CUSTOMERS}{c2.pk}/", {"name": "Ama S."}).status_code == 200


def test_out_of_scope_customer_is_404_for_ba_on_detail_history_and_edit(
    users: dict[str, Any], setup_customer_data: dict[str, Any]
) -> None:
    ba = client_as(users["ba"])
    c2 = setup_customer_data["customer2"]  # never bought at branch A
    assert call(ba, "GET", f"{CUSTOMERS}{c2.pk}/").status_code == 404
    assert call(ba, "GET", f"{CUSTOMERS}{c2.pk}/sales/").status_code == 404
    assert call(ba, "GET", f"{CUSTOMERS}999999/").status_code == 404
    assert call(ba, "GET", f"{CUSTOMERS}{setup_customer_data['customer1'].pk}/").status_code == 200
    assert call(ba, "GET", CUSTOMERS + "?search=Ama").json()["count"] == 0


def test_branch_scope_follows_the_branch_of_the_sale(
    users: dict[str, Any], locations: dict[str, Any], make_user: Any, setup_customer_data: dict[str, Any]
) -> None:
    ba_b = client_as(make_user("branch_admin", "b"))
    c1 = setup_customer_data["customer1"]
    assert call(ba_b, "GET", f"{CUSTOMERS}{c1.pk}/").status_code == 404  # bought at A only
    sell_to(ba_b, setup_customer_data["item"], "0241111111", "Kofi Mensah", 3)
    res = call(ba_b, "GET", f"{CUSTOMERS}{c1.pk}/sales/")
    assert res.status_code == 200
    body = res.json()
    assert body["summary"]["sales_count"] == 1 and body["summary"]["lifetime_spend"] == "3000.00"
    assert {s["branch_name"] for s in body["sales"]} == {"Branch B"}
    sa = call(client_as(users["sa"]), "GET", f"{CUSTOMERS}{c1.pk}/sales/").json()
    assert sa["summary"]["sales_count"] == 2 and sa["summary"]["lifetime_spend"] == "5000.00"
    assert sa["summary"]["branches_used"] == ["Branch A", "Branch B"]


def test_front_staff_is_limited_to_the_working_branch(
    users: dict[str, Any], locations: dict[str, Any], setup_customer_data: dict[str, Any]
) -> None:
    c1 = setup_customer_data["customer1"]
    fs = client_as(users["fs"])  # no working branch yet: nothing in scope
    assert call(fs, "GET", CUSTOMERS).json()["count"] == 0
    assert call(fs, "GET", f"{CUSTOMERS}{c1.pk}/").status_code == 404
    assert call(fs, "PUT", "/api/v1/working-branch/", {"branch_id": locations["b"].pk}).status_code == 200
    assert call(fs, "GET", CUSTOMERS).json()["count"] == 0
    assert call(fs, "GET", f"{CUSTOMERS}{c1.pk}/sales/").status_code == 404
    assert call(fs, "PUT", "/api/v1/working-branch/", {"branch_id": locations["a"].pk}).status_code == 200
    assert call(fs, "GET", CUSTOMERS).json()["count"] == 1
    hist = call(fs, "GET", f"{CUSTOMERS}{c1.pk}/sales/")
    assert hist.status_code == 200 and len(hist.json()["sales"]) == 1
    assert call(fs, "PATCH", f"{CUSTOMERS}{c1.pk}/", {"name": "x"}).status_code == 403


def test_sa_and_wa_see_all_customers_regardless_of_working_branch(
    users: dict[str, Any], locations: dict[str, Any], setup_customer_data: dict[str, Any]
) -> None:
    sa = client_as(users["sa"])
    call(sa, "PUT", "/api/v1/working-branch/", {"branch_id": locations["b"].pk})
    assert call(sa, "GET", CUSTOMERS).json()["count"] == 2


def test_history_includes_a_cancelled_sale_flagged_and_excludes_it_from_the_summary(
    users: dict[str, Any], setup_customer_data: dict[str, Any]
) -> None:
    ba = client_as(users["ba"])
    item, c1 = setup_customer_data["item"], setup_customer_data["customer1"]
    second = sell_to(ba, item, "0241111111", "Kofi Mensah", 1, "900.00")
    done = call(ba, "POST", f"/api/v1/sales/{second['id']}/cancel/", {"reason": "wrong item"})
    assert done.status_code == 200, done.content
    for key in ("ba", "sa"):
        body = call(client_as(users[key]), "GET", f"{CUSTOMERS}{c1.pk}/sales/").json()
        statuses = {s["reference"]: s["status"] for s in body["sales"]}
        assert statuses[second["reference"]] == "cancelled"
        assert len(body["sales"]) == 2
        assert body["summary"]["sales_count"] == 1
        assert body["summary"]["lifetime_spend"] == "2000.00"
        assert body["summary"]["average_sale"] == "2000.00"
        assert body["summary"]["last_purchase_at"] is not None


def test_a_customer_with_only_a_cancelled_sale_stays_in_scope_of_that_branch(
    users: dict[str, Any], setup_customer_data: dict[str, Any]
) -> None:
    ba = client_as(users["ba"])
    only = sell_to(ba, setup_customer_data["item"], "0243333333", "Yaw Boateng")
    assert call(ba, "POST", f"/api/v1/sales/{only['id']}/cancel/", {"reason": "mistake"}).status_code == 200
    found = call(ba, "GET", CUSTOMERS + "?search=Yaw").json()
    assert found["count"] == 1
    cid = found["results"][0]["id"]
    body = call(ba, "GET", f"{CUSTOMERS}{cid}/sales/").json()
    assert body["summary"]["sales_count"] == 0 and body["summary"]["lifetime_spend"] == "0.00"
    assert body["summary"]["first_purchase_at"] is None and body["sales"][0]["status"] == "cancelled"


def test_history_and_summary_never_carry_minimum_or_cost(
    users: dict[str, Any], setup_customer_data: dict[str, Any]
) -> None:
    c1 = setup_customer_data["customer1"]
    for key in ("sa", "wa", "ba"):
        text = call(client_as(users[key]), "GET", f"{CUSTOMERS}{c1.pk}/sales/").content.decode()
        for banned in ("min_price", "unit_cost", "average_cost", "100.00", "min_price_snapshot"):
            assert banned not in text


def test_bad_customer_input_is_a_standard_error(
    users: dict[str, Any], setup_customer_data: dict[str, Any]
) -> None:
    sa = client_as(users["sa"])
    c1 = setup_customer_data["customer1"]
    bad = call(sa, "PATCH", f"{CUSTOMERS}{c1.pk}/", {"email": "not-an-email"})
    assert bad.status_code == 400 and bad.json()["errors"][0]["field"] == "email"
    assert call(sa, "PATCH", f"{CUSTOMERS}999999/", {"name": "x"}).status_code == 404


def test_the_customer_list_caps_the_limit(users: dict[str, Any]) -> None:
    Customer.objects.bulk_create([Customer(phone=f"+2332400{n:05d}", name=f"Cust {n}") for n in range(101)])
    body = call(client_as(users["sa"]), "GET", "/api/v1/customers/", {"limit": 100000}).json()
    assert body["count"] == 101 and len(body["results"]) == 100

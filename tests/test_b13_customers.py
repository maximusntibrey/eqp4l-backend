"""B13.9 and B13.16 (CR5): the customer on every sale, one customer per normalised phone number.

Same phone in any Ghana format is one customer; same name with another phone is another; two sales at the same
moment with a new phone create one customer; the audit trail never carries the personal details.
"""

from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from threading import Barrier
from typing import Any

import pytest
from django.db import IntegrityError, connection, transaction

from audit.models import AuditEvent
from config.errors import ApiError
from customers.models import Customer
from customers.phone import InvalidPhone, normalise_phone
from customers.services import update_customer
from inventory.models import Brand, Item, ItemPrice
from sales.models import Sale
from tests import factories
from tests.api import call, client_as
from tests.test_b6_sales import stock

pytestmark = pytest.mark.django_db
SALES = "/api/v1/sales/"


@pytest.fixture
def item(locations: dict[str, Any]) -> Item:
    row = Item.objects.create(
        sku="SKU-C",
        name="Customer item",
        category=factories.category("Laptop"),
        brand=Brand.objects.create(name="HP"),
        status="active",
    )
    ItemPrice.objects.create(item=row, min_price=Decimal("10.00"), max_price=Decimal("10.00"))
    stock(locations["a"], row, 50)
    return row


def sale(client: Any, item: Item, customer: Any, **extra: Any) -> Any:
    body: dict[str, Any] = {"payment_method": "cash", "lines": [{"item_id": item.pk, "quantity": 1}]}
    if customer is not None:
        body["customer"] = customer
    return call(client, "POST", SALES, body, **extra)


# ---- the phone number is the identity --------------------------------------------------------------------


@pytest.mark.parametrize(
    "raw",
    [
        "0244123456",
        "024 412 3456",
        "024-412-3456",
        "(024) 412 3456",
        "+233244123456",
        "+233 24 412 3456",
        "233244123456",
        "233 24 412 3456",
        "00233244123456",
        " 0244123456 ",
    ],
)
def test_every_ghana_format_normalises_to_one_canonical_number(raw: str) -> None:
    assert normalise_phone(raw) == "+233244123456"


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "abc",
        "024412345",
        "02441234567",
        "+2330244123456",
        "444123456",
        "0644123456",
        "+233 14 412 3456",
        "12",
        "+0123456789",
    ],
)
def test_unusable_numbers_are_refused(raw: str) -> None:
    with pytest.raises(InvalidPhone):
        normalise_phone(raw)


def test_a_number_from_another_country_needs_its_country_code() -> None:
    assert normalise_phone("+44 20 7946 0958") == "+442079460958"
    assert normalise_phone("0044 20 7946 0958") == "+442079460958"
    with pytest.raises(InvalidPhone):
        normalise_phone(
            "020 7946 0958 12345"
        )  # a local-looking number is read as Ghana, and is the wrong length


# ---- B13.9: name and contact on every sale ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("customer", "field"),
    [
        (None, "customer"),
        ({}, "customer"),
        ({"phone": "0244123456"}, "customer.name"),
        ({"name": "   ", "phone": "0244123456"}, "customer.name"),
        ({"name": "Ama"}, "customer.phone"),
        ({"name": "Ama", "phone": "12"}, "customer.phone"),
        ({"name": "Ama", "phone": "0244123456", "email": "not-an-email"}, "customer.email"),
        ({"name": "A" * 201, "phone": "0244123456"}, "customer.name"),
    ],
)
def test_a_sale_without_a_valid_customer_is_refused_and_saves_nothing(
    customer: Any, field: str, users: dict[str, Any], item: Item
) -> None:
    response = sale(client_as(users["ba"]), item, customer)
    assert response.status_code == 400, response.content
    assert response.json()["code"] == "validation_error" and response.json()["errors"][0]["field"] == field
    assert not Sale.objects.exists() and not Customer.objects.exists()


def test_the_email_is_optional(users: dict[str, Any], item: Item) -> None:
    ba = client_as(users["ba"])
    plain = sale(ba, item, {"name": "Ama Mensah", "phone": "0244123456"})
    assert plain.status_code == 201, plain.content
    assert plain.json()["customer"]["email"] == ""
    with_mail = sale(ba, item, {"name": "Kofi Boateng", "phone": "0201234567", "email": "kofi@example.com"})
    assert with_mail.json()["customer"]["email"] == "kofi@example.com"


def test_the_sale_shows_its_customer_to_sa_ba_and_fs_and_to_no_other_role(
    users: dict[str, Any], locations: dict[str, Any], item: Item
) -> None:
    made = sale(client_as(users["ba"]), item, {"name": "Ama Mensah", "phone": "024 412 3456"})
    body = made.json()
    assert body["customer"]["name"] == "Ama Mensah" and body["customer"]["phone"] == "+233244123456"
    assert body["customer"]["reference"] == f"CUS-{body['customer']['id']:06d}"
    sa, fs = client_as(users["sa"]), client_as(users["fs"])
    call(fs, "PUT", "/api/v1/working-branch/", {"branch_id": locations["a"].pk})
    for client in (client_as(users["ba"]), fs, sa):
        assert call(client, "GET", f"{SALES}{body['id']}/").json()["customer"]["phone"] == "+233244123456"
        assert call(client, "GET", SALES).json()["results"][0]["customer"]["name"] == "Ama Mensah"
    for key in ("wa", "cw"):  # no sales access at all, so never the customer of a sale
        assert call(client_as(users[key]), "GET", f"{SALES}{body['id']}/").status_code == 403


def test_another_branchs_sale_and_its_customer_stay_hidden(
    users: dict[str, Any], locations: dict[str, Any], item: Item, make_user: Any
) -> None:
    stock(locations["b"], item, 5)
    ba_b = make_user("branch_admin", "b")
    made = sale(client_as(ba_b), item, {"name": "Ama Mensah", "phone": "0244123456"})
    assert made.status_code == 201
    assert call(client_as(users["ba"]), "GET", f"{SALES}{made.json()['id']}/").status_code == 404
    assert "0244123456" not in call(client_as(users["ba"]), "GET", SALES).content.decode()


# ---- B13.16: one customer per phone ----------------------------------------------------------------------


def test_the_same_phone_in_any_format_reuses_one_customer_and_keeps_its_details(
    users: dict[str, Any], item: Item
) -> None:
    ba = client_as(users["ba"])
    formats = ["0244123456", "+233 24 412 3456", "233244123456", "(024) 412-3456"]
    names = ["Ama Mensah", "Ama M.", "Someone Else", "Ama Mensah"]
    ids = {
        sale(ba, item, {"name": n, "phone": p}).json()["customer"]["id"]
        for p, n in zip(formats, names, strict=True)
    }
    assert len(ids) == 1 and Customer.objects.count() == 1
    customer = Customer.objects.get()
    assert (
        customer.name == "Ama Mensah" and customer.phone == "+233244123456"
    )  # a sale never rewrites a customer
    assert customer.sales.count() == 4


def test_the_same_name_with_a_different_phone_is_a_different_customer(
    users: dict[str, Any], item: Item
) -> None:
    ba = client_as(users["ba"])
    one = sale(ba, item, {"name": "Ama Mensah", "phone": "0244123456"}).json()["customer"]["id"]
    two = sale(ba, item, {"name": "Ama Mensah", "phone": "0244123457"}).json()["customer"]["id"]
    assert one != two and Customer.objects.count() == 2


def test_the_database_refuses_a_duplicate_or_a_non_canonical_phone(item: Item) -> None:
    Customer.objects.create(phone="+233244123456", name="Ama")
    with pytest.raises(IntegrityError), transaction.atomic():
        Customer.objects.create(phone="+233244123456", name="Twin")
    for bad in ("0244123456", "+233 244123456", "abc", "+0123456789"):
        with pytest.raises(IntegrityError), transaction.atomic():
            Customer.objects.create(phone=bad, name="Bad")
    with pytest.raises(IntegrityError), transaction.atomic():
        Customer.objects.create(phone="+233244123499", name="   ")


def test_consent_is_stored_with_the_time_for_a_new_customer_only(users: dict[str, Any], item: Item) -> None:
    ba = client_as(users["ba"])
    wording = "I agree to be contacted about offers."
    assert sale(ba, item, {"name": "Ama", "phone": "0244123456", "consent_text": wording}).status_code == 201
    customer = Customer.objects.get()
    assert customer.consent_text == wording and customer.consent_at is not None
    stamped = customer.consent_at
    sale(ba, item, {"name": "Ama", "phone": "0244123456", "consent_text": "other wording"})
    customer.refresh_from_db()
    assert customer.consent_text == wording and customer.consent_at == stamped
    sale(ba, item, {"name": "Kofi", "phone": "0201234567"})
    assert Customer.objects.get(name="Kofi").consent_at is None


def test_audit_events_carry_no_personal_details(users: dict[str, Any], item: Item) -> None:
    made = sale(
        client_as(users["ba"]),
        item,
        {"name": "Ama Mensah", "phone": "0244123456", "email": "ama@example.com"},
    )
    assert made.status_code == 201
    created = AuditEvent.objects.get(action="customer_created")
    assert created.target_ref == made.json()["customer"]["reference"]
    recorded = AuditEvent.objects.get(action="sale_recorded")
    assert recorded.after_values["customer"] == created.target_ref  # type: ignore[index]
    text = " ".join(str((e.before_values, e.after_values, e.target_ref)) for e in AuditEvent.objects.all())
    for secret in ("Ama", "Mensah", "0244123456", "233244123456", "ama@example.com"):
        assert secret not in text, secret


def test_a_replay_with_the_same_key_creates_one_sale_and_one_customer(
    users: dict[str, Any], item: Item
) -> None:
    import uuid

    ba, key = client_as(users["ba"]), str(uuid.uuid4())
    one = sale(ba, item, {"name": "Ama", "phone": "0244123456"}, key=key)
    two = sale(ba, item, {"name": "Ama", "phone": "0244123456"}, key=key)
    assert (
        one.json()["id"] == two.json()["id"] and Sale.objects.count() == 1 and Customer.objects.count() == 1
    )


@pytest.mark.django_db(transaction=True)
def test_two_parallel_sales_with_the_same_new_phone_create_one_customer(
    users: dict[str, Any], item: Item
) -> None:
    barrier = Barrier(2)

    def go(fmt: str) -> int:
        client = client_as(users["ba"])
        barrier.wait()
        try:
            return int(sale(client, item, {"name": "Ama", "phone": fmt}).status_code)
        finally:
            connection.close()

    with ThreadPoolExecutor(2) as pool:
        codes = [f.result() for f in [pool.submit(go, "0244123456"), pool.submit(go, "+233 24 412 3456")]]
    assert codes == [201, 201]
    assert Customer.objects.count() == 1 and Sale.objects.count() == 2
    assert Customer.objects.get().sales.count() == 2


# ---- edits (used by the customer endpoints, B14.18) ------------------------------------------------------


def test_only_sa_and_wa_edit_a_customer_and_the_audit_names_fields_not_values(users: dict[str, Any]) -> None:
    customer = Customer.objects.create(phone="+233244123456", name="Ama Mensah", email="old@example.com")
    for key in ("ba", "fs", "cw"):
        with pytest.raises(ApiError) as denied:
            update_customer(None, users[key], customer.pk, {"name": "X"})
        assert denied.value.status == 403
    done = update_customer(
        None, users["wa"], customer.pk, {"name": "Ama M. Mensah", "email": "new@example.com"}
    )
    assert done.name == "Ama M. Mensah" and done.email == "new@example.com" and done.phone == "+233244123456"
    event = AuditEvent.objects.get(action="customer_updated")
    assert event.before_values == {"fields": ["name", "email"]} == event.after_values
    assert "Mensah" not in str((event.before_values, event.after_values)) and "example.com" not in str(
        event.after_values
    )
    update_customer(None, users["sa"], customer.pk, {"name": "Ama M. Mensah"})  # no change: no new event
    assert AuditEvent.objects.filter(action="customer_updated").count() == 1


@pytest.mark.parametrize("changes", [{}, {"phone": "0201234567"}, {"name": "  "}, {"email": "nope"}])
def test_bad_edits_are_refused_and_the_phone_is_never_editable(
    changes: dict[str, str], users: dict[str, Any]
) -> None:
    customer = Customer.objects.create(phone="+233244123456", name="Ama")
    with pytest.raises(ApiError) as bad:
        update_customer(None, users["sa"], customer.pk, changes)
    assert bad.value.status == 400
    customer.refresh_from_db()
    assert customer.phone == "+233244123456" and customer.name == "Ama"


def test_editing_an_unknown_customer_is_a_404(users: dict[str, Any]) -> None:
    with pytest.raises(ApiError) as missing:
        update_customer(None, users["sa"], 999999, {"name": "X"})
    assert missing.value.status == 404

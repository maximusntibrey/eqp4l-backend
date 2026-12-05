"""B14.15 (CR5c): the sales report engine. Scope enforced in the query, totals reconcile with the sales,
PDF, CSV and XLSX exports, every generation audit-logged. (A report only reads; there is no concurrent write
to race, so there is no concurrency test: the reconciliation tests cover the consistency.)"""

import csv
import hashlib
import io
import re
import zipfile
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from django.utils import timezone as dj_timezone
from rest_framework.test import APIClient

from audit.models import AuditEvent
from inventory.models import Item, ItemPrice
from sales.models import Sale, SaleStatus
from tests import factories
from tests.api import call, client_as
from tests.test_b6_sales import stock
from tests.test_b14_price_audit import at_branch

URL = "/api/v1/reports/sales/"
CUSTOMER = {"name": "Ama Mensah", "phone": "0244123456"}
TODAY = dj_timezone.now().date()
PERIOD = {
    "date_from": (TODAY - timedelta(days=1)).isoformat(),
    "date_to": (TODAY + timedelta(days=1)).isoformat(),
}
YEAR = {"date_from": "2026-01-01", "date_to": "2026-12-31"}


@pytest.fixture(autouse=True)
def _plain_pdf(settings: Any) -> None:
    settings.PDF_COMPRESSION = False


def make_item(sku: str, category: Any, low: str, high: str, name: str = "") -> Item:
    item = Item.objects.create(sku=sku, name=name or f"Name {sku}", category=category, status="active")
    ItemPrice.objects.create(item=item, min_price=Decimal(low), max_price=Decimal(high))
    return item


def make_sale(client: Any, lines: list[tuple[Item, int, str]], method: str = "cash") -> dict[str, Any]:
    body = {
        "payment_method": method,
        "customer": CUSTOMER,
        "lines": [{"item_id": i.pk, "quantity": q, "unit_price": p} for i, q, p in lines],
    }
    response = call(client, "POST", "/api/v1/sales/", body)
    assert response.status_code == 201, response.content
    return dict(response.json())


@pytest.fixture
def world(users: dict[str, Any], locations: dict[str, Any]) -> dict[str, Any]:
    laptop, phone = factories.category("Laptop"), factories.category("Phone")
    lp = make_item("LP-1", laptop, "80.00", "100.00", name="=HYPERLINK(1)")  # a hostile name
    ph = make_item("PH-1", phone, "40.00", "50.00")
    a, b = locations["a"], locations["b"]
    for place in (a, b):
        stock(place, lp, 30)
        stock(place, ph, 30)
    ba = at_branch(users, "ba", a)
    fs = at_branch(users, "fs", a)
    sa = at_branch(users, "sa", b)
    make_sale(ba, [(lp, 2, "90.00"), (ph, 1, "50.00")])  # list 250, discount 20, net 230
    make_sale(fs, [(lp, 1, "100.00")], "mobile_money")  # list 100, discount 0, net 100
    make_sale(sa, [(lp, 3, "80.00")])  # at B: list 300, discount 60, net 240
    gone = make_sale(ba, [(lp, 1, "95.00")])
    assert (
        call(ba, "POST", f"/api/v1/sales/{gone['id']}/cancel/", {"reason": "Changed mind"}).status_code == 200
    )
    return {"lp": lp, "ph": ph, "ba": ba, "fs": fs, "sa": sa, "gone": gone}


def get(client: Any, **params: Any) -> Any:
    return client.get(URL, {**PERIOD, **params})


def test_super_admin_totals_over_every_branch_reconcile_with_the_sales(
    users: dict[str, Any], world: dict[str, Any]
) -> None:
    report = get(client_as(users["sa"])).json()
    s = report["summary"]
    assert report["report"] == "sales" and report["filters"]["Branch"] == "All branches"
    assert (s["sales_count"], s["units"]) == (3, 7)
    assert (s["list_total"], s["discount_total"], s["net_total"]) == ("650.00", "80.00", "570.00")
    assert (s["cancelled_count"], s["cancelled_total"]) == (1, "95.00")
    completed = Sale.objects.filter(status=SaleStatus.COMPLETED)
    assert sum(x.total for x in completed) == Decimal("570.00")
    for name, rows in report["sections"].items():
        assert sum(Decimal(r["net_total"]) for r in rows) == Decimal("570.00"), name
        assert sum(r["units"] for r in rows) == 7, name
        assert sum(Decimal(r["discount_total"]) for r in rows) == Decimal("80.00"), name
        assert sum(Decimal(r["list_total"]) for r in rows) == Decimal("650.00"), name


def test_the_breakdowns_by_item_category_staff_branch_method_and_day(
    users: dict[str, Any], world: dict[str, Any], locations: dict[str, Any]
) -> None:
    sections = get(client_as(users["sa"])).json()["sections"]
    items = {r["sku"]: r for r in sections["by_item"]}
    assert items["LP-1"]["units"] == 6 and items["LP-1"]["net_total"] == "520.00"
    assert items["PH-1"]["units"] == 1 and items["PH-1"]["net_total"] == "50.00"
    assert {r["category"]: r["net_total"] for r in sections["by_category"]} == {
        "Laptop": "520.00",
        "Phone": "50.00",
    }
    staff = {r["staff_id"]: r["net_total"] for r in sections["by_staff"]}
    assert staff == {
        users["ba"].login_id: "230.00",
        users["fs"].login_id: "100.00",
        users["sa"].login_id: "240.00",
    }
    assert {r["branch_name"]: r["net_total"] for r in sections["by_branch"]} == {
        "Branch A": "330.00",
        "Branch B": "240.00",
    }
    assert {r["payment_method"]: r["net_total"] for r in sections["by_payment_method"]} == {
        "cash": "470.00",
        "mobile_money": "100.00",
    }
    assert len(sections["by_day"]) == 1 and re.fullmatch(r"\d{4}-\d{2}-\d{2}", sections["by_day"][0]["day"])


def test_a_branch_admin_sees_only_the_own_branch(users: dict[str, Any], world: dict[str, Any]) -> None:
    report = get(client_as(users["ba"])).json()
    s = report["summary"]
    assert (s["sales_count"], s["units"], s["net_total"], s["discount_total"]) == (2, 4, "330.00", "20.00")
    assert [r["branch_name"] for r in report["sections"]["by_branch"]] == ["Branch A"]
    assert report["filters"]["Branch"] == "Branch A"


def test_a_branch_admin_asking_for_another_branch_is_refused(
    users: dict[str, Any], locations: dict[str, Any], world: dict[str, Any]
) -> None:
    response = get(client_as(users["ba"]), branch=locations["b"].pk)
    assert response.status_code == 403 and response.json()["code"] == "wrong_branch"
    own = get(client_as(users["ba"]), branch=locations["a"].pk)
    assert own.status_code == 200 and own.json()["summary"]["net_total"] == "330.00"


def test_the_super_admin_can_narrow_to_one_branch(
    users: dict[str, Any], locations: dict[str, Any], world: dict[str, Any]
) -> None:
    s = get(client_as(users["sa"]), branch=locations["b"].pk).json()["summary"]
    assert (s["sales_count"], s["net_total"]) == (1, "240.00")


def test_filters_by_category_item_staff_and_payment_method(
    users: dict[str, Any], world: dict[str, Any]
) -> None:
    sa = client_as(users["sa"])
    phone = world["ph"].category_id
    assert get(sa, category_id=phone).json()["summary"]["net_total"] == "50.00"
    assert get(sa, item_id=world["lp"].pk).json()["summary"]["net_total"] == "520.00"
    assert get(sa, staff_id=users["fs"].pk).json()["summary"]["net_total"] == "100.00"
    mobile = get(sa, payment_method="mobile_money").json()
    assert (
        mobile["summary"]["net_total"] == "100.00" and mobile["filters"]["Payment method"] == "mobile_money"
    )


def test_the_period_is_whole_days_and_inclusive(users: dict[str, Any], world: dict[str, Any]) -> None:
    ordered = list(Sale.objects.order_by("id"))
    moments = [
        datetime(2026, 3, 2, 0, 0, 0, tzinfo=UTC),  # first second of the 2nd
        datetime(2026, 3, 2, 23, 59, 59, tzinfo=UTC),  # last second of the 2nd
        datetime(2026, 3, 3, 0, 0, 0, tzinfo=UTC),  # the next day
        datetime(2026, 3, 1, 23, 59, 59, tzinfo=UTC),  # the day before
    ]
    for sale, moment in zip(ordered, moments, strict=True):
        Sale.objects.filter(pk=sale.pk).update(sold_at=moment)  # Ghana is UTC+0, Accra days equal UTC days
    sa = client_as(users["sa"])
    s = get(sa, date_from="2026-03-02", date_to="2026-03-02").json()["summary"]
    assert s["sales_count"] == 2  # the first two sales (the cancelled one is the fourth)
    one_more = get(sa, date_from="2026-03-02", date_to="2026-03-03").json()["summary"]
    assert one_more["sales_count"] == 3


@pytest.mark.parametrize("who", ["wa", "fs", "cw"])
def test_the_other_roles_are_refused(who: str, users: dict[str, Any], world: dict[str, Any]) -> None:
    response = get(client_as(users[who]))
    assert response.status_code == 403 and response.json()["code"] == "permission_denied"
    assert not AuditEvent.objects.filter(action="report_generated").exists()


def test_anonymous_is_refused() -> None:
    assert APIClient().get(URL, PERIOD).status_code in (401, 403)


@pytest.mark.parametrize(
    ("params", "field"),
    [
        ({"date_from": "2026-01-01"}, "date_to"),
        ({"date_to": "2026-01-01"}, "date_from"),
        ({"date_from": "not-a-date", "date_to": "2026-01-01"}, "date_from"),
        ({"date_from": "2026-02-01", "date_to": "2026-01-01"}, "date_to"),
        ({"date_from": "2024-01-01", "date_to": "2026-01-01"}, "date_to"),
        ({**YEAR, "export": "docx"}, "export"),
        ({**YEAR, "branch": "x"}, "branch"),
        ({**YEAR, "category_id": 99999}, "category_id"),
        ({**YEAR, "item_id": 99999}, "item_id"),
        ({**YEAR, "staff_id": 99999}, "staff_id"),
        ({**YEAR, "payment_method": "barter"}, "payment_method"),
    ],
)
def test_bad_input_is_the_standard_error_naming_the_field(
    params: dict[str, Any], field: str, users: dict[str, Any]
) -> None:
    response = client_as(users["sa"]).get(URL, params)
    assert response.status_code == 400 and response.json()["code"] == "validation_error"
    assert response.json()["errors"][0]["field"] == field


def test_a_warehouse_is_not_a_branch_filter(users: dict[str, Any], locations: dict[str, Any]) -> None:
    response = client_as(users["sa"]).get(URL, {**YEAR, "branch": locations["wh"].pk})
    assert response.status_code == 400 and response.json()["errors"][0]["field"] == "branch"


def test_an_empty_period_gives_zero_totals(users: dict[str, Any], world: dict[str, Any]) -> None:
    report = client_as(users["sa"]).get(URL, {"date_from": "2001-01-01", "date_to": "2001-01-31"}).json()
    s = report["summary"]
    assert (s["sales_count"], s["units"], s["net_total"], s["cancelled_total"]) == (0, 0, "0.00", "0.00")
    assert all(rows == [] for rows in report["sections"].values())


def test_no_minimum_and_no_cost_in_any_output(users: dict[str, Any], world: dict[str, Any]) -> None:
    sa = client_as(users["sa"])
    texts = [get(sa).content.decode()]
    for kind in ("csv", "pdf", "xlsx"):
        texts.append(get(sa, export=kind).content.decode("latin-1"))
    for text in texts:
        low = text.lower()
        assert "min_price" not in low and "unit_cost" not in low and "average_cost" not in low
        assert "minimum" not in low


def test_csv_export_has_the_figures_and_neutralises_formulas(
    users: dict[str, Any], world: dict[str, Any]
) -> None:
    response = get(client_as(users["sa"]), export="csv")
    assert response.status_code == 200
    assert response["Content-Type"].startswith("text/csv") and response["Cache-Control"] == "no-store"
    assert (
        response["Content-Disposition"].endswith('.csv"')
        and "sales-report" in response["Content-Disposition"]
    )
    rows = list(csv.reader(io.StringIO(response.content.decode("utf-8-sig"))))
    flat = {tuple(r[:2]) for r in rows if len(r) >= 2}
    assert ("Net total (GHS)", "570.00") in flat and ("Discount total (GHS)", "80.00") in flat
    hostile = [r for r in rows if "HYPERLINK" in "".join(r)]
    assert hostile and all(r[1].startswith("'=HYPERLINK") for r in hostile)  # never starts with "="
    assert not any(c.startswith("=") for r in rows for c in r)


def sheet_names(book: zipfile.ZipFile) -> list[str]:
    return re.findall(r'<sheet name="([^"]+)"', book.read("xl/workbook.xml").decode())


def test_xlsx_export_is_a_workbook_with_numbers_and_no_formulas(
    users: dict[str, Any], world: dict[str, Any]
) -> None:
    response = get(client_as(users["sa"]), export="xlsx")
    assert response.status_code == 200
    assert response["Content-Type"] == "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    book = zipfile.ZipFile(io.BytesIO(response.content))
    assert sheet_names(book)[:3] == ["Summary", "By item", "By category"]
    summary = book.read("xl/worksheets/sheet1.xml").decode()
    assert "<v>570</v>" in summary and "<f>" not in summary
    texts = book.read("xl/sharedStrings.xml").decode()
    assert "=HYPERLINK(1)" in texts  # stored as text
    for name in book.namelist():
        if name.startswith("xl/worksheets/"):
            assert "<f>" not in book.read(name).decode()


def test_pdf_export_is_a_pdf_with_the_totals(users: dict[str, Any], world: dict[str, Any]) -> None:
    response = get(client_as(users["sa"]), export="pdf")
    assert response.status_code == 200 and response["Content-Type"] == "application/pdf"
    body = response.content
    assert body.startswith(b"%PDF-") and b"Sales report" in body and b"570.00" in body and b"650.00" in body


def test_every_generation_is_audit_logged_with_the_filters_and_a_content_hash(
    users: dict[str, Any], locations: dict[str, Any], world: dict[str, Any]
) -> None:
    ba = client_as(users["ba"])
    get(ba)
    exported = get(ba, export="csv", category_id=world["lp"].category_id)
    first, second = AuditEvent.objects.filter(action="report_generated").order_by("id")
    assert first.actor_login_id == users["ba"].login_id and first.actor_role == "branch_admin"
    assert first.target_type == "report" and first.target_ref == "sales"
    assert first.location_id == locations["a"].pk
    one, two = first.after_values or {}, second.after_values or {}
    assert one["format"] == "json" and one["sha256"] is None
    assert two["format"] == "csv"
    assert two["sha256"] == hashlib.sha256(exported.content).hexdigest()
    assert two["filters"]["category_id"] == world["lp"].category_id
    assert two["rows"]["by_item"] == 1
    assert "Ama" not in str(two)


def test_super_admin_all_branches_event_has_no_location(users: dict[str, Any], world: dict[str, Any]) -> None:
    get(client_as(users["sa"]))
    assert AuditEvent.objects.get(action="report_generated").location_id is None


def test_the_report_never_changes_a_sale_or_stock(users: dict[str, Any], world: dict[str, Any]) -> None:
    before = (list(Sale.objects.values_list("pk", "total", "status")), Item.objects.count())
    get(client_as(users["sa"]), export="xlsx")
    after = (list(Sale.objects.values_list("pk", "total", "status")), Item.objects.count())
    assert before == after


def test_a_second_run_of_the_same_report_gives_the_same_figures(
    users: dict[str, Any], world: dict[str, Any]
) -> None:
    sa = client_as(users["sa"])
    one, two = get(sa).json(), get(sa).json()
    assert one["summary"] == two["summary"] and one["sections"] == two["sections"]


@pytest.mark.parametrize("url", ["/api/v1/reports/sales/", "/api/v1/reports/stock/"])
def test_report_reads_are_throttled(url: str, settings: Any, users: dict[str, Any]) -> None:
    """A report is the heaviest read: 429 with Retry-After past the `reads` rate, per signed-in user."""
    settings.THROTTLE_RATES = {**settings.THROTTLE_RATES, "reads": "2/min"}
    sa = client_as(users["sa"])
    codes = [call(sa, "GET", url, YEAR).status_code for _ in range(3)]
    assert codes[:2] == [200, 200] and codes[2] == 429

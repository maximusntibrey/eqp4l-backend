"""B17.2 (CR10): CSV import review flow. Duplicates dropped and listed, incomplete rows returned as fixable,
nothing imported before the user confirms; the confirm re-checks everything."""

import uuid
from typing import Any

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from rest_framework.test import APIClient

from audit.models import AuditEvent
from inventory import import_review
from inventory.models import ImportBatch, Item, ItemCost, StockBalance
from stock_ledger.models import StockMovement
from tests import factories
from tests.api import call, client_as

REVIEW = "/api/v1/item-imports/review/"
CONFIRM = "/api/v1/item-imports/confirm/"
HEADER = "category,brand,model,ram_gb,sku,opening_quantity,unit_cost,max_price,min_price,name"


@pytest.fixture(autouse=True)
def schema(locations: Any) -> None:
    laptop = factories.category("Laptop")
    factories.attribute(laptop, "brand", "text")
    factories.attribute(laptop, "model", "text")
    factories.attribute(laptop, "ram_gb", "number")
    factories.attribute(laptop, "tags", "multiselect", options=["a", "b"])
    factories.category("Phone")


def upload(text: str | bytes) -> SimpleUploadedFile:
    return SimpleUploadedFile("stock.csv", text if isinstance(text, bytes) else text.encode("utf-8"))


def review(client: APIClient, text: str | bytes, location: Any = None) -> Any:
    data: dict[str, Any] = {"file": upload(text)}
    if location is not None:
        data["location_id"] = location.pk
    return client.post(REVIEW, data, format="multipart", HTTP_IDEMPOTENCY_KEY=str(uuid.uuid4()))


def confirm(client: APIClient, rows: list[dict[str, Any]], location: Any = None, key: Any = None) -> Any:
    body: dict[str, Any] = {"rows": rows}
    if location is not None:
        body["location_id"] = location.pk
    return call(client, "POST", CONFIRM, body, key=key)


def nothing_written() -> bool:
    return not (
        Item.objects.exists()
        or ItemCost.objects.exists()
        or StockMovement.objects.exists()
        or ImportBatch.objects.exists()
        or AuditEvent.objects.filter(action__in=["csv_import_committed", "item_created"]).exists()
    )


def rows_of(report: dict[str, Any], pile: str) -> dict[int, Any]:
    return {r["row"]: r for r in report[pile]}


@pytest.fixture
def wa(users: dict[str, Any]) -> APIClient:
    return client_as(users["wa"])


# ---- review ----------------------------------------------------------------------------------------------


def test_a_clean_file_is_all_ready_and_nothing_is_written(wa: APIClient, locations: Any) -> None:
    text = f"{HEADER}\nLaptop,HP,250,8,,10,1200.50,,,N\nLaptop,Dell,5420,16,,4,15.00,,,N\n"
    resp = review(wa, text, locations["wh"])
    assert resp.status_code == 200, resp.content
    body = resp.json()
    assert body["committed"] is False and body["batch_reference"] is None and body["rows"] == 2
    assert sorted(rows_of(body, "ready")) == [2, 3] and body["to_fix"] == [] and body["duplicates"] == []
    assert rows_of(body, "ready")[2]["cells"]["brand"] == "HP"
    assert nothing_written()


def test_rows_identical_to_an_earlier_row_are_dropped_and_listed(wa: APIClient, locations: Any) -> None:
    text = (
        f"{HEADER}\n"
        "Laptop,HP,250,8,,10,1200,,,N\n"
        "laptop, hp ,250,8,,3,1200,,,N\n"  # same item: case and spaces do not matter
        "Laptop,HP,250,16,,3,1200,,,N\n"  # different RAM: a different item
        "Laptop,HP,250,8,,1,1,,,N\n"  # same as row 2 again
    )
    body = review(wa, text, locations["wh"]).json()
    assert sorted(rows_of(body, "ready")) == [2, 4]
    dups = rows_of(body, "duplicates")
    assert sorted(dups) == [3, 5]
    assert dups[3]["of_row"] == 2 and "row 2" in dups[3]["reason"] and dups[3]["of_sku"] is None
    assert dups[5]["of_row"] == 2
    assert nothing_written() is True


def test_rows_identical_to_an_existing_item_are_dropped_and_name_the_item(
    wa: APIClient, locations: Any
) -> None:
    laptop = factories.category("Laptop")
    item = Item.objects.create(
        sku="SKU-000001",
        name="HP 250",
        category=laptop,
        dynamic_attributes={"name": "N", "brand": "HP", "model": "250", "ram_gb": 8},
    )
    text = f"{HEADER}\nLaptop,hp,250,8,,10,1200,,,N\nLaptop,HP,250,32,,10,1200,,,N\n"
    body = review(wa, text, locations["wh"]).json()
    dup = rows_of(body, "duplicates")[2]
    assert dup["of_sku"] == item.sku and item.sku in dup["reason"]
    assert sorted(rows_of(body, "ready")) == [3]
    assert Item.objects.count() == 1 and not StockMovement.objects.exists()


def test_multiselect_values_are_compared_without_order(wa: APIClient, locations: Any) -> None:
    text = "category,tags,name,brand,opening_quantity,unit_cost\nLaptop,a;b,N,B,1,5\nLaptop,b;a,N,B,2,5\n"
    body = review(wa, text, locations["wh"]).json()
    assert sorted(rows_of(body, "ready")) == [2] and sorted(rows_of(body, "duplicates")) == [3]


def test_incomplete_rows_come_back_fixable_with_every_missing_field(wa: APIClient, locations: Any) -> None:
    text = (
        f"{HEADER}\n"
        "Laptop,HP,250,8,,10,1200,,,N\n"
        "Laptop,Dell,5420,16,,,,,,N\n"  # no quantity, no cost
        ",Acer,A1,4,,2,10,,,N\n"  # no category
        "Laptop,Asus,X1,abc,,2,10,,,N\n"  # attribute is not a number
        "Laptop,Lenovo,T14,8,,2,10,50,60,N\n"  # minimum above maximum
        "Tablet,Samsung,T,1,,2,10,,,N\n"  # unknown category
    )
    body = review(wa, text, locations["wh"]).json()
    assert sorted(rows_of(body, "ready")) == [2]
    fix = rows_of(body, "to_fix")
    assert sorted(fix) == [3, 4, 5, 6, 7]
    assert {e["field"] for e in fix[3]["errors"]} == {"opening_quantity", "unit_cost"}
    assert [e["field"] for e in fix[4]["errors"]] == ["category"]
    assert fix[5]["errors"][0]["field"] == "ram_gb"
    assert fix[6]["errors"][0]["field"] == "min_price"
    assert fix[7]["errors"][0]["field"] == "category"
    assert fix[3]["cells"]["brand"] == "Dell"  # the row comes back whole, to be edited
    assert nothing_written()


def test_a_row_naming_only_an_existing_sku_is_a_stock_row_not_a_duplicate(
    wa: APIClient, locations: Any
) -> None:
    Item.objects.create(
        sku="SKU-000009",
        name="N",
        category=factories.category("Laptop"),
        dynamic_attributes={"name": "N", "brand": "HP"},
    )
    text = (
        f"{HEADER}\n"
        ",,,,SKU-000009,5,10,,,N\n"  # stock for the existing item
        ",,,,sku-000009,5,10,,,N\n"  # the same again: a duplicate of row 2
        "Laptop,Dell,,,SKU-000009,5,10,,,N\n"  # claims the SKU with other details
        "Laptop,HP,,,SKU-000009,5,10,,,N\n"  # claims the SKU with the same details: a duplicate of the item
    )
    body = review(wa, text, locations["wh"]).json()
    assert sorted(rows_of(body, "ready")) == [2]
    assert sorted(rows_of(body, "duplicates")) == [3, 5]
    assert rows_of(body, "duplicates")[5]["of_sku"] == "SKU-000009"
    assert "different details" in rows_of(body, "to_fix")[4]["errors"][0]["message"]


@pytest.mark.parametrize(
    "text, fragment",
    [
        ("", "empty"),
        (f"{HEADER}\n", "no data rows"),
        ("category,category,opening_quantity,unit_cost\nLaptop,Laptop,1,1\n", "Repeated columns"),
        (b"\xff\xfe\x00bad", "UTF-8"),
    ],
)
def test_only_a_broken_file_is_refused_as_a_whole(
    wa: APIClient, locations: Any, text: Any, fragment: str
) -> None:
    resp = review(wa, text, locations["wh"])
    assert resp.status_code == 400 and fragment in resp.json()["errors"][0]["message"]
    assert nothing_written()


def test_unknown_columns_are_ignored_and_listed_and_missing_columns_become_fixable_rows(
    wa: APIClient, locations: Any
) -> None:
    head = "category,brand,model,nonsense,name,selling_price"
    text = f"{head}\nLaptop,HP,250,x,HP 250,99\nLaptop,Dell,5420,y,,\n"
    resp = review(wa, text, locations["wh"])
    assert resp.status_code == 200, resp.content
    body = resp.json()
    ignored = body["ignored_columns"]
    assert [i.split(" ")[0] for i in ignored] == ["nonsense", "selling_price"]  # name is a real column again
    assert "min_price and max_price" in ignored[1]
    assert body["ready"] == [] and sorted(rows_of(body, "to_fix")) == [2, 3]
    row = rows_of(body, "to_fix")[2]
    assert "nonsense" not in row["cells"] and row["cells"]["opening_quantity"] == ""
    assert row["cells"]["unit_cost"] == ""
    assert {e["field"] for e in row["errors"]} == {"opening_quantity", "unit_cost"}
    assert nothing_written()


def test_a_missing_category_column_makes_new_rows_fixable(wa: APIClient, locations: Any) -> None:
    body = review(wa, "brand,opening_quantity,unit_cost\nHP,1,5\n", locations["wh"]).json()
    assert body["ignored_columns"] == []
    fix = rows_of(body, "to_fix")[2]
    assert fix["cells"]["category"] == "" and fix["errors"][0]["field"] == "category"


def test_a_clean_file_has_no_ignored_columns(wa: APIClient, locations: Any) -> None:
    body = review(wa, f"{HEADER}\nLaptop,HP,250,8,,10,5,,,N\n", locations["wh"]).json()
    assert body["ignored_columns"] == []


def test_confirm_after_filling_the_missing_cells_imports(wa: APIClient, locations: Any) -> None:
    text = "category,brand,model,nonsense\nLaptop,HP,250,x\n"
    body = review(wa, text, locations["wh"]).json()
    fix = body["to_fix"][0]
    fix["cells"].update({"name": "N", "opening_quantity": "3", "unit_cost": "10"})
    resp = confirm(wa, [{"row": fix["row"], "cells": fix["cells"]}], locations["wh"])
    assert resp.status_code == 200, resp.content
    assert resp.json()["committed"] is True and resp.json()["imported"] == 1
    assert StockBalance.objects.get().on_hand == 3


def test_confirm_tolerates_the_extra_marker_the_review_returned(wa: APIClient, locations: Any) -> None:
    text = "category,brand,name,opening_quantity,unit_cost\nLaptop,HP,N,2,5,surplus\n"
    fix = review(wa, text, locations["wh"]).json()["to_fix"][0]
    assert fix["cells"]["_extra"] == "1"
    resp = confirm(wa, [{"row": fix["row"], "cells": fix["cells"]}], locations["wh"])
    assert resp.status_code == 200 and resp.json()["committed"] is True


def test_the_one_step_import_stays_strict_about_columns(wa: APIClient, locations: Any) -> None:
    for text, fragment in (
        ("category,nonsense,opening_quantity,unit_cost\nLaptop,x,1,1\n", "Unknown columns"),
        ("category,opening_quantity\nLaptop,1\n", "Missing columns"),
    ):
        resp = wa.post(
            "/api/v1/item-imports/",
            {"file": upload(text), "dry_run": "true", "location_id": locations["wh"].pk},
            format="multipart",
            HTTP_IDEMPOTENCY_KEY=str(uuid.uuid4()),
        )
        assert resp.status_code == 400 and fragment in resp.json()["errors"][0]["message"]


# ---- confirm ---------------------------------------------------------------------------------------------


def test_nothing_is_imported_until_confirm_and_confirm_imports_the_reviewed_rows(
    wa: APIClient, locations: Any, users: dict[str, Any]
) -> None:
    text = (
        f"{HEADER}\nLaptop,HP,250,8,,10,1200.50,,,N\nLaptop,HP,250,8,,3,1200,,,N\nLaptop,Dell,5420,,,,,,,N\n"
    )
    report = review(wa, text, locations["wh"]).json()
    assert nothing_written() and len(report["duplicates"]) == 1 and len(report["to_fix"]) == 1
    fixed = report["to_fix"][0]
    fixed["cells"].update({"ram_gb": "16", "opening_quantity": "4", "unit_cost": "900"})
    rows = [{"row": r["row"], "cells": r["cells"]} for r in report["ready"]] + [
        {"row": fixed["row"], "cells": fixed["cells"]}
    ]
    resp = confirm(wa, rows, locations["wh"])
    assert resp.status_code == 200, resp.content
    done = resp.json()
    assert done["committed"] is True and done["batch_reference"].startswith("IMP-")
    assert done["imported"] == 2 and done["items_created"] == 2 and done["opening_quantity_total"] == 14
    assert Item.objects.count() == 2
    assert sorted(StockBalance.objects.values_list("on_hand", flat=True)) == [4, 10]
    assert StockMovement.objects.count() == 2 and ImportBatch.objects.count() == 1
    assert AuditEvent.objects.filter(action="csv_import_committed").count() == 1
    assert AuditEvent.objects.filter(action="item_created").count() == 2
    assert "unit_cost" not in str(AuditEvent.objects.get(action="csv_import_committed").after_values)
    assert ItemCost.objects.count() == 2


def test_confirm_with_a_row_still_incomplete_imports_nothing(wa: APIClient, locations: Any) -> None:
    rows = [
        {
            "row": 2,
            "cells": {
                "category": "Laptop",
                "name": "N",
                "brand": "HP",
                "opening_quantity": "1",
                "unit_cost": "5",
            },
        },
        {
            "row": 3,
            "cells": {
                "category": "Laptop",
                "name": "N",
                "brand": "Dell",
                "opening_quantity": "",
                "unit_cost": "5",
            },
        },
    ]
    resp = confirm(wa, rows, locations["wh"])
    assert resp.status_code == 200
    body = resp.json()
    assert body["committed"] is False and body["batch_reference"] is None and body["imported"] == 0
    assert [r["row"] for r in body["to_fix"]] == [3] and body["to_fix"][0]["errors"][0][
        "field"
    ] == "opening_quantity"
    assert nothing_written()


def test_confirm_drops_duplicates_again_because_it_trusts_nothing(wa: APIClient, locations: Any) -> None:
    cells = {"category": "Laptop", "name": "N", "brand": "HP", "opening_quantity": "2", "unit_cost": "5"}
    resp = confirm(wa, [{"row": 2, "cells": cells}, {"row": 3, "cells": dict(cells)}], locations["wh"])
    body = resp.json()
    assert (
        body["committed"] is True and body["imported"] == 1 and [d["row"] for d in body["duplicates"]] == [3]
    )
    assert Item.objects.count() == 1
    again = confirm(wa, [{"row": 2, "cells": cells}], locations["wh"]).json()  # now an existing item
    assert again["committed"] is False and len(again["duplicates"]) == 1 and Item.objects.count() == 1
    assert StockMovement.objects.count() == 1


def test_confirm_is_idempotent(wa: APIClient, locations: Any) -> None:
    rows = [
        {
            "row": 2,
            "cells": {
                "category": "Laptop",
                "name": "N",
                "brand": "HP",
                "opening_quantity": "2",
                "unit_cost": "5",
            },
        }
    ]
    key = uuid.uuid4()
    first = confirm(wa, rows, locations["wh"], key=key)
    second = confirm(wa, rows, locations["wh"], key=key)
    assert first.json() == second.json() and first.json()["committed"] is True
    assert (
        Item.objects.count() == 1 and StockMovement.objects.count() == 1 and ImportBatch.objects.count() == 1
    )
    clash = confirm(
        wa,
        [
            {
                "row": 2,
                "cells": {
                    "category": "Laptop",
                    "name": "N",
                    "brand": "X",
                    "opening_quantity": "1",
                    "unit_cost": "1",
                },
            }
        ],
        locations["wh"],
        key=key,
    )
    assert clash.status_code == 409


@pytest.mark.parametrize(
    "rows",
    [
        [],
        [{"row": 2, "cells": {"category": "Laptop", "nonsense": "x"}}],
        [{"row": 2, "cells": {"category": "Laptop"}}, {"row": 2, "cells": {"category": "Phone"}}],
        [{"row": 1, "cells": {"category": "Laptop"}}],
        [{"row": 2, "cells": {"category": "x" * 600}}],
        [{"row": 2, "cells": {"category": ""}}],
        [{"row": 2, "cells": {"_extra": "1"}}],
    ],
)
def test_confirm_bad_input_gets_the_standard_error(
    wa: APIClient, locations: Any, rows: list[dict[str, Any]]
) -> None:
    resp = confirm(wa, rows, locations["wh"])
    assert resp.status_code == 400 and resp.json()["code"] == "validation_error"
    assert nothing_written()


def test_confirm_needs_the_key_header(wa: APIClient, locations: Any) -> None:
    resp = call(wa, "POST", CONFIRM, {"rows": [], "location_id": locations["wh"].pk}, key=False)
    assert resp.status_code == 400


def test_the_one_step_import_still_works_unchanged(wa: APIClient, locations: Any) -> None:
    text = f"{HEADER}\nLaptop,HP,250,8,,10,1200.50,,,N\n"
    resp = wa.post(
        "/api/v1/item-imports/",
        {"file": upload(text), "dry_run": "false", "location_id": locations["wh"].pk},
        format="multipart",
        HTTP_IDEMPOTENCY_KEY=str(uuid.uuid4()),
    )
    assert resp.status_code == 200 and resp.json()["committed"] is True
    assert ImportBatch.objects.get().file_name == "stock.csv"


# ---- who and where ---------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "role, ok", [("sa", True), ("wa", True), ("ba", False), ("fs", False), ("cw", False)]
)
def test_role_matrix_on_both_steps(users: dict[str, Any], locations: Any, role: str, ok: bool) -> None:
    client = client_as(users[role])
    text = f"{HEADER}\nLaptop,HP,250,8,,10,1200,,,N\n"
    first = review(client, text, locations["wh"])
    cells = {"category": "Laptop", "name": "N", "brand": "HP", "opening_quantity": "1", "unit_cost": "1"}
    second = confirm(client, [{"row": 2, "cells": cells}], locations["wh"])
    assert (first.status_code, second.status_code) == ((200, 200) if ok else (403, 403))
    assert Item.objects.count() == (1 if ok else 0)


def test_unauthenticated_is_refused(locations: Any) -> None:
    assert review(APIClient(), f"{HEADER}\nLaptop,HP,250,8,,10,1200,,,N\n", locations["wh"]).status_code in (
        401,
        403,
    )


def test_a_branch_is_refused_and_so_is_an_unknown_location(wa: APIClient, locations: Any) -> None:
    text = f"{HEADER}\nLaptop,HP,250,8,,10,1200,,,N\n"
    assert review(wa, text, locations["a"]).status_code in (400, 403)
    bad = wa.post(
        REVIEW,
        {"file": upload(text), "location_id": 99999},
        format="multipart",
        HTTP_IDEMPOTENCY_KEY=str(uuid.uuid4()),
    )
    assert bad.status_code == 400
    assert confirm(wa, [{"row": 2, "cells": {"category": "Laptop"}}], locations["a"]).status_code in (
        400,
        403,
    )
    assert nothing_written()


def test_location_defaults_to_the_users_own_warehouse(wa: APIClient) -> None:
    resp = review(wa, f"{HEADER}\nLaptop,HP,250,8,,10,1200,,,N\n")
    assert resp.status_code == 200 and resp.json()["location_id"]


# ---- unit ------------------------------------------------------------------------------------------------


def test_normalisation_ignores_case_spacing_and_order() -> None:
    assert import_review._norm("  Hello   World ") == "hello world"
    assert import_review._norm(["B", "a"]) == ["a", "b"]
    assert import_review._norm(5) == 5

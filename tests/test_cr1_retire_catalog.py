"""B11.3 (CR1): the hard-coded catalogue is gone. Categories, fields and activation rules come only from
Category and Attribute rows. Covers the grep rule, the model, the write/read shapes of the retired key_specs
field, a brand-new category used end to end, and the CSV import columns."""

import re
import uuid
from pathlib import Path
from typing import Any

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection

from inventory.models import Brand, Item
from tests import factories
from tests.api import call, client_as
from tests.test_items_api import ITEMS, png, upload

ROOT = Path(__file__).resolve().parent.parent
# Names of the former fixed catalogue: no non-test, non-migration code may mention them.
FORBIDDEN = [
    r"inventory\.catalog",
    r"\bKEY_SPECS\b",
    r"\bSUBTYPES\b",
    r"\bCONDITIONS\b",
    r"\bGRADES\b",
    r"validate_key_specs",
    r"ATTRIBUTE_COLUMNS",
    r"\bprocessor\b",
    r"\bram_gb\b",
    r"\bstorage_gb\b",
    r"\bstorage_type\b",
    r"\bcompatible_models\b",
    r"\bquality_type\b",
    r"\bLaptop\b",
    r"\bAccessory\b",
]
SKIP_DIRS = {".venv", "venv", "tests", "migrations", "docs", "backups", "media", "__pycache__", ".git"}


def source_files() -> list[Path]:
    return [
        p
        for p in ROOT.rglob("*.py")
        if not SKIP_DIRS & set(p.relative_to(ROOT).parts) and p.name != "manage.py"
    ]


def test_no_category_or_field_name_in_application_code() -> None:
    hits = [
        f"{path.relative_to(ROOT)}: {pattern}"
        for path in source_files()
        for pattern in FORBIDDEN
        if re.search(pattern, path.read_text(encoding="utf-8"))
    ]
    assert hits == []
    assert not (ROOT / "inventory" / "catalog.py").exists()


def test_scripts_do_not_hard_code_catalogue_names_either() -> None:
    text = (ROOT / "scripts" / "api-smoke.py").read_text(encoding="utf-8")
    assert not re.search(r"ram_gb|processor|storage_type|item-field-definitions.*key_specs", text)


@pytest.mark.django_db
def test_items_table_has_no_key_specs_column() -> None:
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT column_name FROM information_schema.columns WHERE table_name = 'inventory_item'"
        )
        columns = {row[0] for row in cursor.fetchall()}
    assert "key_specs" not in columns and "dynamic_attributes" in columns
    assert "key_specs" not in {f.name for f in Item._meta.get_fields()}


@pytest.fixture
def brand(db: None) -> Brand:
    return Brand.objects.create(name="HP")


def test_key_specs_is_retired_but_the_contract_shape_stays(users: dict[str, Any], brand: Brand) -> None:
    """Contract compatibility until B13.4: key_specs is read as {} and only an empty value is accepted."""
    sa = client_as(users["sa"])
    cat = factories.category("Tablet")
    data = {"name": "Slate", "category_id": cat.pk, "brand_id": brand.pk}
    created = call(sa, "POST", ITEMS, {**data, "key_specs": {}})
    assert created.status_code == 201 and created.json()["key_specs"] == {}
    refused = call(sa, "POST", ITEMS, {**data, "name": "Slate 2", "key_specs": {"ram_gb": 8}})
    assert refused.status_code == 400 and refused.json()["errors"][0]["field"] == "key_specs"
    row = sa.get(f"{ITEMS}{created.json()['id']}/").json()
    assert row["key_specs"] == {} and Item.objects.count() == 1
    patched = call(sa, "PATCH", f"{ITEMS}{row['id']}/", {"key_specs": {"x": 1}})
    assert patched.status_code == 400


def test_a_brand_new_category_works_end_to_end(users: dict[str, Any], brand: Brand) -> None:
    sa = client_as(users["sa"])
    made = call(sa, "POST", "/api/v1/categories/", {"internal_key": "bikes", "name": "Bikes"}).json()
    base = f"/api/v1/categories/{made['id']}/attributes/"
    wheel = call(sa, "POST", base, {"internal_key": "wheel_in", "name": "Wheel", "data_type": "number"})
    assert wheel.status_code == 201
    call(
        sa,
        "POST",
        base,
        {"internal_key": "frame", "name": "Frame", "data_type": "select", "options": ["S", "M"]},
    )
    item = call(
        sa,
        "POST",
        ITEMS,
        {
            "name": "Trail",
            "category_id": made["id"],
            "brand_id": brand.pk,
            "dynamic_attributes": {"wheel_in": 29},
        },
    ).json()
    defs = sa.get("/api/v1/item-field-definitions/", {"category_id": made["id"]}).json()
    assert {"wheel_in", "frame"} <= {d["key"] for d in defs}
    # activation depends only on Attribute.required
    assert upload(sa, item["id"], png()).status_code == 200
    url = f"{ITEMS}{item['id']}/status/"
    flag = f"{base}{wheel.json()['id']}/"
    assert call(sa, "PATCH", flag, {"required": True}).status_code == 200
    assert call(sa, "PATCH", f"{ITEMS}{item['id']}/", {"dynamic_attributes": {}}).status_code == 200
    blocked = call(sa, "POST", url, {"status": "active"})
    assert (
        blocked.status_code == 400 and blocked.json()["errors"][0]["field"] == "dynamic_attributes.wheel_in"
    )
    assert (
        call(sa, "PATCH", f"{ITEMS}{item['id']}/", {"dynamic_attributes": {"wheel_in": 27}}).status_code
        == 200
    )
    assert call(sa, "POST", url, {"status": "active"}).status_code == 200


def test_a_category_without_required_attributes_activates_with_only_an_image(
    users: dict[str, Any], brand: Brand
) -> None:
    sa = client_as(users["sa"])
    cat = factories.category("Plain")
    made = call(sa, "POST", ITEMS, {"name": "P", "category_id": cat.pk, "brand_id": brand.pk}).json()
    assert call(sa, "POST", f"{ITEMS}{made['id']}/status/", {"status": "active"}).status_code == 400
    upload(sa, made["id"], png())
    assert call(sa, "POST", f"{ITEMS}{made['id']}/status/", {"status": "active"}).status_code == 200


def test_field_definitions_follow_attribute_changes(users: dict[str, Any]) -> None:
    cat = factories.category("Gear")
    factories.attribute(cat, "weight", "decimal", required=True)
    factories.attribute(cat, "tags", "multiselect", options=["a", "b"])
    factories.attribute(cat, "old", "text", is_active=False)
    fs = client_as(users["fs"])
    defs = {d["key"]: d for d in fs.get("/api/v1/item-field-definitions/", {"category_id": cat.pk}).json()}
    assert defs["weight"]["type"] == "decimal" and defs["weight"]["required"] is True
    assert defs["tags"]["type"] == "choice" and defs["tags"]["choices"] == ["a", "b"]
    assert "old" not in defs  # a deactivated attribute cannot be set, so it is not offered
    assert {"name", "brand_id"} <= set(defs)


# ---- CSV import: columns beyond the base ones are attribute keys of the row's category ----

IMPORT = "/api/v1/item-imports/"


def _csv(client: Any, text: str, location: Any, *, dry_run: bool = True) -> Any:
    return client.post(
        IMPORT,
        {
            "file": SimpleUploadedFile("s.csv", text.encode()),
            "dry_run": "true" if dry_run else "false",
            "location_id": location.pk,
        },
        format="multipart",
        HTTP_IDEMPOTENCY_KEY=str(uuid.uuid4()),
    )


def test_csv_attribute_columns_come_from_the_categories(
    users: dict[str, Any], locations: dict[str, Any], brand: Brand
) -> None:
    cat = factories.category("Bikes")
    factories.attribute(cat, "wheel_in", "number")
    factories.attribute(cat, "frame", "select", options=["S", "M"])
    factories.attribute(cat, "electric", "boolean")
    factories.attribute(cat, "weight_kg", "decimal")
    factories.attribute(cat, "extras", "multiselect", options=["bell", "light"])
    sa = client_as(users["sa"])
    head = "name,category,brand,opening_quantity,unit_cost,wheel_in,frame,electric,weight_kg,extras\n"
    good = head + "Trail,Bikes,HP,2,100.00,29,M,true,13.5,bell;light\n"
    done = _csv(sa, good, locations["wh"], dry_run=False)
    assert done.status_code == 200 and done.json()["committed"] is True, done.content
    values = Item.objects.get(name="Trail").dynamic_attributes
    assert values == {
        "wheel_in": 29,
        "frame": "M",
        "electric": True,
        "weight_kg": "13.5",
        "extras": ["bell", "light"],
    }


def test_csv_attribute_errors_name_the_row_and_column(
    users: dict[str, Any], locations: dict[str, Any], brand: Brand
) -> None:
    bikes = factories.category("Bikes")
    factories.attribute(bikes, "wheel_in", "number")
    factories.attribute(bikes, "frame", "select", options=["S", "M"])
    other = factories.category("Pumps")
    factories.attribute(other, "psi", "number")
    sa = client_as(users["sa"])
    head = "name,category,brand,opening_quantity,unit_cost,wheel_in,frame,psi\n"
    text = (
        head
        + "A,Bikes,HP,1,1.00,big,M,\n"  # not a whole number
        + "B,Bikes,HP,1,1.00,29,XL,\n"  # not an option
        + "C,Bikes,HP,1,1.00,29,M,30\n"  # psi is not an attribute of Bikes
        + "D,Pumps,HP,1,1.00,,,30\n"  # fine
    )
    response = _csv(sa, text, locations["wh"])
    errors = {(e["row"], e["field"]) for e in response.json()["errors"]}
    assert response.status_code == 200 and errors == {(2, "wheel_in"), (3, "frame"), (4, "psi")}
    assert Item.objects.count() == 0  # a dry run keeps nothing


def test_csv_header_matching_no_attribute_anywhere_is_refused(
    users: dict[str, Any], locations: dict[str, Any], brand: Brand
) -> None:
    factories.category("Bikes")
    sa = client_as(users["sa"])
    for retired in ("subtype", "model_name", "grade", "made_up"):
        text = f"name,category,brand,opening_quantity,unit_cost,{retired}\nX,Bikes,HP,1,1.00,v\n"
        response = _csv(sa, text, locations["wh"])
        assert response.status_code == 400 and retired in response.json()["errors"][0]["message"]

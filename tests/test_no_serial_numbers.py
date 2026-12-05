"""B12.6 (CR7): owner decision 2026-11-30, no per-unit serial numbers anywhere. Individual units, if ever
needed, are modelled with custom category attributes (CR1). Nothing in the code, the models, the
database or the published contract may carry a serial number."""

import re
from pathlib import Path

import pytest
import yaml
from django.apps import apps
from django.db import connection

ROOT = Path(__file__).resolve().parent.parent
SERIAL = re.compile(r"serial[ _-]?(number|no)\b|\bserial\b|\bimei\b|\bunit_id\b", re.IGNORECASE)
SKIP_DIRS = {".venv", "venv", "tests", "docs", "backups", "media", "__pycache__", ".git"}


def test_no_python_source_mentions_a_serial_number() -> None:
    hits = [
        str(path.relative_to(ROOT))
        for path in ROOT.rglob("*.py")
        if not SKIP_DIRS & set(path.relative_to(ROOT).parts)
        and SERIAL.search(path.read_text(encoding="utf-8"))
    ]
    assert hits == []  # migrations included: no field was ever added


def test_no_model_field_is_a_serial_number() -> None:
    names = [
        f"{model.__name__}.{field.name}"
        for model in apps.get_models()
        for field in model._meta.get_fields()
        if SERIAL.search(field.name)
    ]
    assert names == []


@pytest.mark.django_db
def test_no_database_column_is_a_serial_number() -> None:
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT table_name, column_name FROM information_schema.columns WHERE table_schema='public'"
        )
        columns = [f"{t}.{c}" for t, c in cursor.fetchall() if SERIAL.search(c)]
    assert columns == []


def test_the_published_contract_has_no_serial_number_property_or_parameter() -> None:
    spec = yaml.safe_load((ROOT / "docs" / "api" / "openapi.yaml").read_text(encoding="utf-8"))
    found: list[str] = []

    def walk(node: object, trail: str) -> None:
        if isinstance(node, dict):
            for key, value in node.items():
                if SERIAL.search(str(key)):
                    found.append(f"{trail}/{key}")
                walk(value, f"{trail}/{key}")
        elif isinstance(node, list):
            for index, value in enumerate(node):
                walk(value, f"{trail}[{index}]")
        elif isinstance(node, str) and SERIAL.search(node):
            found.append(f"{trail} = {node[:60]}")

    walk(spec, "")
    assert found == []


def test_the_decision_is_written_down() -> None:
    erd = (ROOT / "docs" / "design" / "ERD.md").read_text(encoding="utf-8")
    requirements = (ROOT / "docs" / "3-Backend-Requirements.md").read_text(encoding="utf-8")
    for text in (erd, requirements):
        assert "no serial numbers" in text.lower()
        assert "custom" in text.lower() and "attribute" in text.lower()

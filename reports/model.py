"""One neutral report shape shared by the engines (sales, stock) and the renderers (JSON, PDF, CSV, XLSX).

Engines fill a `Report`; nothing here knows about a database. Cells hold Python values: `text` a str, `int` an
int, `money` a Decimal (GHS, 2 dp). The renderers format them, so every output carries the same figures.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Any

from inventory.services import money

TEXT, INT, MONEY = "text", "int", "money"


@dataclass(frozen=True)
class Column:
    key: str
    label: str
    kind: str = TEXT


@dataclass(frozen=True)
class Metric:
    key: str
    label: str
    value: Any
    kind: str = INT


@dataclass
class Table:
    key: str
    title: str
    columns: list[Column]
    rows: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class Report:
    kind: str  # "sales" | "stock"
    title: str
    generated_at: datetime
    filters: list[tuple[str, str]]
    summary: list[Metric]
    tables: list[Table]


def cell_text(value: Any, kind: str) -> str:
    """The text of one cell: money with exactly 2 decimals, integers plain, text as it is."""
    if value is None:
        return ""
    if kind == MONEY:
        return money(Decimal(value)) or ""
    return str(value)


def to_json(report: Report) -> dict[str, Any]:
    def plain(row: Mapping[str, Any], columns: list[Column]) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for column in columns:
            value = row.get(column.key)
            out[column.key] = cell_text(value, MONEY) if column.kind == MONEY and value is not None else value
        return out

    return {
        "report": report.kind,
        "title": report.title,
        "generated_at": report.generated_at.isoformat().replace("+00:00", "Z"),
        "filters": dict(report.filters),
        "summary": {
            m.key: (cell_text(m.value, MONEY) if m.kind == MONEY else m.value) for m in report.summary
        },
        "sections": {t.key: [plain(r, t.columns) for r in t.rows] for t in report.tables},
    }

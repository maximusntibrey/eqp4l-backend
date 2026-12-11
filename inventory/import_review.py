"""CR10 (B17.2): the CSV import review flow. Nothing is imported before the user confirms.

Step 1, `review_items`: the file is read and every row is sorted into one of three piles; nothing is written.
- duplicates: the row is the same item as an existing item or as an earlier row of the file. It is dropped and
  listed back with the reason. "Same item" means the same SKU, or (no SKU) the same category and the same
  attribute values, compared without case and surrounding spaces. A row that only names the SKU of an existing
  item (no category or attribute cells) is a stock row for that item, not a duplicate.
- to_fix: the row has missing or wrong data. It is returned with its cells and a message per field, so the
  user can complete it. The file is not rejected for these.
- ready: the row is complete and valid.
Only a broken file (encoding, header, size, no rows) is refused as a whole.

Step 2, `confirm_items`: the user sends back every row it wants imported (ready rows and the corrected ones).
The server checks them all again and drops duplicates again; if any row is still incomplete nothing is
imported and the rows to fix come back. Otherwise the batch is committed in one transaction exactly like the
one-step import (opening balances through the stock service, audit, idempotent).
The server keeps no state between the two steps: the confirm carries the rows, and is never trusted.
"""

import json
import uuid
from dataclasses import dataclass
from typing import Any

from django.conf import settings
from django.core.files.uploadedfile import UploadedFile
from django.db import transaction
from django.http import HttpRequest
from rest_framework.exceptions import ValidationError

from accounts.models import User
from branches.models import Location, LocationKind
from config.errors import ApiError, flatten
from inventory import imports
from inventory.category_services import ensure_locked_attributes
from inventory.imports import BASE_COLUMNS, EXTRA, LOCKED_COLUMNS, MAX_ROWS, REQUIRED_COLUMNS, RowPlan
from inventory.models import Attribute, Category, Item
from roles.permissions import require_action, require_location
from roles.services import active_role

MAX_CELL = 500
Cells = dict[str, str]


@dataclass
class Duplicate:
    line_no: int
    cells: Cells
    reason: str
    of_row: int | None = None
    of_sku: str | None = None


def _norm(value: Any) -> Any:
    if isinstance(value, str):
        return " ".join(value.split()).casefold()
    if isinstance(value, list):
        return sorted(_norm(v) for v in value)
    return value


def _identity(cells: Cells, categories: dict[str, Category | None]) -> tuple[str, str] | None:
    """(sku, attribute key) of a row, or None when the row is too broken to tell what item it is."""
    sku = _norm(cells.get("sku", ""))
    name = cells.get("category", "").strip()
    if not name:
        return (sku, "") if sku else None
    if name.casefold() not in categories:
        categories[name.casefold()] = Category.objects.filter(name__iexact=name).first()
    category = categories[name.casefold()]
    if category is None:
        return None
    ensure_locked_attributes(category)  # B18.1: the name and brand columns belong to every category
    try:
        attributes = imports._attribute_values(category, cells)
    except (ApiError, ValidationError):
        return None
    key = json.dumps([category.pk, {k: _norm(v) for k, v in sorted(attributes.items())}], sort_keys=True)
    return (sku, key)


class _Index:
    """Existing items, read once before any row creates one: by SKU and by (category, attributes)."""

    def __init__(self) -> None:
        self.by_sku: dict[str, tuple[str, str]] = {}
        self.by_attrs: dict[str, str] = {}
        for sku, category_id, values in Item.objects.values_list("sku", "category_id", "dynamic_attributes"):
            key = json.dumps(
                [category_id, {k: _norm(v) for k, v in sorted((values or {}).items())}], sort_keys=True
            )
            self.by_sku[sku.casefold()] = (sku, key)
            self.by_attrs.setdefault(key, sku)


def _find_duplicate(
    line_no: int,
    cells: Cells,
    identity: tuple[str, str] | None,
    existing: _Index,
    earlier: dict[tuple[str, str], int],
) -> Duplicate | list[dict[str, str]] | None:
    """A Duplicate, a list of problems (the SKU belongs to a different item), or None."""
    if identity is None:
        return None
    sku, key = identity
    if sku and sku in existing.by_sku:
        found_sku, found_key = existing.by_sku[sku]
        if key and key == found_key:
            return Duplicate(line_no, cells, f"Same as the existing item {found_sku}.", of_sku=found_sku)
        if key:
            return [{"field": "sku", "message": f"{found_sku} is an existing item with different details."}]
    elif not sku and key in existing.by_attrs:
        found_sku = existing.by_attrs[key]
        return Duplicate(line_no, cells, f"Same as the existing item {found_sku}.", of_sku=found_sku)
    if identity in earlier:
        return Duplicate(
            line_no, cells, f"Same item as row {earlier[identity]} of this file.", of_row=earlier[identity]
        )
    earlier[identity] = line_no
    return None


def _missing(cells: Cells, existing: _Index) -> list[dict[str, str]]:
    """Every required cell that is empty, in one list (the plan reports only the first error of a row)."""
    out = []
    sku = cells.get("sku", "").casefold()
    new_item = not sku or sku not in existing.by_sku
    # B18.1: a new item is named and branded in the file; a stock row for an existing item is not
    needed = (["category", *LOCKED_COLUMNS] if new_item else []) + REQUIRED_COLUMNS
    for column in needed:
        if not cells.get(column, "").strip():
            message = {
                "unit_cost": "The unit cost is required.",
                "name": "Enter the name.",
                "brand": "Enter the brand.",
            }.get(column, "This column is needed.")
            out.append({"field": column, "message": message})
    return out


def _errors_of(exc: Exception) -> list[dict[str, str]]:
    if isinstance(exc, ApiError):
        return [{"field": exc.field or "", "message": exc.message}]
    out = []
    for e in flatten(exc.detail):  # type: ignore[attr-defined]
        field = str(e.get("field") or "")
        prefix = "dynamic_attributes."
        out.append(
            {
                "field": field[len(prefix) :] if field.startswith(prefix) else field,
                "message": str(e["message"]),
            }
        )
    return out


def _location(actor: User, request: HttpRequest, location_id: int | None) -> Location:
    require_action(actor, "items.import")
    if location_id is None:
        location = actor.permanent_location
        if location is None:
            raise ApiError(400, "validation_error", "Choose the location to load.", "location_id")
    else:
        location = Location.objects.filter(pk=location_id, is_active=True).first()
        if location is None:
            raise ApiError(400, "validation_error", "Choose an active location.", "location_id")
    require_location(actor, location, request.session)
    if location.kind == LocationKind.BRANCH and not settings.BRANCH_OPENING_IMPORTS_ALLOWED:
        raise ApiError(
            400,
            "validation_error",
            "Branch stock comes from warehouse assignments. Load the opening stock into a warehouse.",
            "location_id",
        )
    return location


def _sort_rows(
    request: HttpRequest, actor: User, location: Location, rows: list[tuple[int, Cells]]
) -> tuple[
    list[RowPlan], list[tuple[int, Cells]], list[tuple[int, Cells, list[dict[str, str]]]], list[Duplicate]
]:
    """Plan every row inside the caller's transaction. Returns plans, ready rows, rows to fix, duplicates."""
    existing = _Index()
    earlier: dict[tuple[str, str], int] = {}
    seen: set[int] = set()
    plans: list[RowPlan] = []
    ready: list[tuple[int, Cells]] = []
    to_fix: list[tuple[int, Cells, list[dict[str, str]]]] = []
    duplicates: list[Duplicate] = []
    categories: dict[str, Category | None] = {}
    for line_no, cells in rows:
        found = _find_duplicate(line_no, cells, _identity(cells, categories), existing, earlier)
        if isinstance(found, Duplicate):
            duplicates.append(found)
            continue
        problems = found or _missing(cells, existing)
        if not problems:
            try:
                with transaction.atomic():  # a failed row leaves nothing behind
                    plans.append(imports._plan_row(request, actor, location, line_no, cells, seen))
            except (ApiError, ValidationError) as exc:
                problems = _errors_of(exc)
        if problems:
            to_fix.append((line_no, cells, problems))
        else:
            ready.append((line_no, cells))
    return plans, ready, to_fix, duplicates


def _dump(rows: list[tuple[int, Cells]]) -> list[dict[str, Any]]:
    return [{"row": n, "cells": c} for n, c in rows]


def _report(
    location: Location,
    total: int,
    ready: list[tuple[int, Cells]],
    to_fix: list[tuple[int, Cells, list[dict[str, str]]]],
    duplicates: list[Duplicate],
) -> dict[str, Any]:
    return {
        "location_id": location.pk,
        "rows": total,
        "ready": _dump(ready),
        "to_fix": [{"row": n, "cells": c, "errors": errs} for n, c, errs in to_fix],
        "duplicates": [
            {"row": d.line_no, "cells": d.cells, "reason": d.reason, "of_row": d.of_row, "of_sku": d.of_sku}
            for d in duplicates
        ],
    }


def review_items(
    request: HttpRequest, actor: User, *, upload: UploadedFile, location_id: int | None
) -> dict[str, Any]:
    """Step 1. Reads the file and sorts its rows; writes nothing."""
    location = _location(actor, request, location_id)
    rows, ignored = imports._parse_file(upload, lenient=True)
    with transaction.atomic():
        _, ready, to_fix, duplicates = _sort_rows(request, actor, location, rows)
        transaction.set_rollback(True)  # planning creates items in this transaction; none of it is kept
    return {
        **_report(location, len(rows), ready, to_fix, duplicates),
        "ignored_columns": ignored,  # listed back, never an error (CR10)
        "committed": False,
        "batch_reference": None,
    }


def _clean_rows(payload: list[dict[str, Any]]) -> list[tuple[int, Cells]]:
    """The rows of a confirm request: line numbers unique, cells only known columns, text only."""
    if not payload:
        raise ApiError(400, "validation_error", "Send at least one row.", "rows")
    if len(payload) > MAX_ROWS:
        raise ApiError(400, "validation_error", f"At most {MAX_ROWS} rows.", "rows")
    allowed = (
        set(BASE_COLUMNS)
        | set(LOCKED_COLUMNS)
        | set(Attribute.objects.values_list("internal_key", flat=True))
    )
    rows: list[tuple[int, Cells]] = []
    numbers: set[int] = set()
    for entry in payload:
        number, raw = entry["row"], entry["cells"]
        if number in numbers:
            raise ApiError(400, "validation_error", f"Row {number} is sent twice.", "rows")
        numbers.add(number)
        raw = {k: v for k, v in raw.items() if k != EXTRA}  # the review's marker for surplus cells
        unknown = sorted(k for k in raw if k not in allowed)
        if unknown:
            raise ApiError(
                400, "validation_error", f"Row {number}: unknown columns {', '.join(unknown)}.", "rows"
            )
        if any(not isinstance(v, str) or len(v) > MAX_CELL for v in raw.values()):
            raise ApiError(
                400,
                "validation_error",
                f"Row {number}: cells are text of up to {MAX_CELL} characters.",
                "rows",
            )
        cells = {k: v.strip() for k, v in raw.items()}
        if any(cells.values()):
            rows.append((number, cells))
    if not rows:
        raise ApiError(400, "validation_error", "Every row is empty.", "rows")
    return sorted(rows)


def confirm_items(
    request: HttpRequest,
    actor: User,
    *,
    rows: list[dict[str, Any]],
    location_id: int | None,
    file_name: str,
    operation_id: uuid.UUID,
) -> dict[str, Any]:
    """Step 2. Checks the confirmed rows again and imports them all, or imports nothing."""
    location = _location(actor, request, location_id)
    cleaned = _clean_rows(rows)
    role = active_role(actor) or ""
    reference: str | None = None
    with transaction.atomic():
        plans, ready, to_fix, duplicates = _sort_rows(request, actor, location, cleaned)
        if to_fix or not plans:
            transaction.set_rollback(True)
        else:
            reference = imports._commit(
                request, actor, role, location, plans, len(plans), file_name[:255], operation_id
            )
    return {
        **_report(location, len(cleaned), [] if reference else ready, to_fix, duplicates),
        "ignored_columns": [],  # a confirm carries rows, not a file
        "committed": reference is not None,
        "batch_reference": reference,
        "imported": len(plans) if reference else 0,
        "items_created": sum(p.created for p in plans) if reference else 0,
        "items_existing": sum(not p.created for p in plans) if reference else 0,
        "opening_quantity_total": sum(p.quantity for p in plans) if reference else 0,
    }

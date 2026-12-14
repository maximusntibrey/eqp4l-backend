"""CR1 (B11.1, B11.2): category and attribute management, and validation of item attribute values.

Categories and attributes are never deleted: they are deactivated (an inactive category cannot be chosen for
new items; an inactive attribute cannot be set, its stored values are kept). `internal_key` and an attribute's
`data_type` are fixed once created, because stored values depend on them. Audit events: category_created,
category_updated, categories_reordered, attribute_created, attribute_updated, attributes_reordered.
"""

import re
import unicodedata
from datetime import date
from decimal import Decimal
from typing import Any

from django.db import IntegrityError, transaction
from django.http import HttpRequest
from rest_framework.exceptions import ValidationError

from accounts.models import User
from audit.services import record_event
from config.errors import ApiError
from inventory.models import Attribute, AttributeDataType, Category
from roles.permissions import require_action
from roles.services import active_role

ATTRIBUTE_KEY = re.compile(r"^[a-z][a-z0-9_]{0,49}$")
KEY_MAX = 50
ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
UNIT_MAX = 20
HELP_MAX = 200
TEXT_MAX = 200
SELECT_TYPES = (AttributeDataType.SELECT, AttributeDataType.MULTISELECT)
# B18.1 (CR18): every category carries these two built-in attributes. Their key is also their CSV column.
LOCKED_KEYS = ("name", "brand")
LOCKED_LABELS = {"name": "Name", "brand": "Brand"}
LOCKED_MESSAGE = "Name and Brand are built in and cannot be changed this way."


def _record(request: HttpRequest, actor: User, action: str, kind: str, ref: str, **values: Any) -> None:
    record_event(
        action,
        request=request,
        actor=actor,
        actor_role=active_role(actor) or "",
        target_type=kind,
        target_ref=ref,
        **values,
    )


def category_values(category: Category) -> dict[str, Any]:
    return {
        "internal_key": category.internal_key,
        "name": category.name,
        "is_active": category.is_active,
        "display_order": category.display_order,
    }


def attribute_values(attribute: Attribute) -> dict[str, Any]:
    return {
        "category": attribute.category.internal_key,
        "internal_key": attribute.internal_key,
        "name": attribute.name,
        "data_type": attribute.data_type,
        "options": attribute.options,
        "required": attribute.required,
        "is_active": attribute.is_active,
        "display_order": attribute.display_order,
        "unit": attribute.unit,
        "help_text": attribute.help_text,
        "is_searchable": attribute.is_searchable,
        "show_in_list": attribute.show_in_list,
        "locked_role": attribute.locked_role,
    }


def generate_attribute_key(category: Category, label: str) -> str:
    """Internal key from the label: lowercase ASCII words joined by underscores, starting with a letter.

    Unique within the category: a clash gets the suffix _2, _3, ... (the caller holds the category lock).
    """
    plain = unicodedata.normalize("NFKD", label).encode("ascii", "ignore").decode()
    base = re.sub(r"[^a-z0-9]+", "_", plain.lower()).strip("_")
    if not base or not base[0].isalpha():
        base = f"attr_{base}".rstrip("_")
    base = base[:KEY_MAX].rstrip("_")
    taken = set(category.attributes.values_list("internal_key", flat=True))
    candidate, number = base, 1
    while candidate in taken:
        number += 1
        suffix = f"_{number}"
        candidate = f"{base[: KEY_MAX - len(suffix)].rstrip('_')}{suffix}"
    return candidate


def _display_text(data: dict[str, Any], field: str, limit: int) -> str:
    text = str(data.get(field, "")).strip()
    if len(text) > limit:
        raise ApiError(400, "validation_error", f"Use at most {limit} characters.", field)
    return text


def _next_order(model: Any, **scope: Any) -> int:
    last = (
        model.objects.filter(**scope)
        .order_by("-display_order")
        .values_list("display_order", flat=True)
        .first()
    )
    return (last or 0) + 1


def _name(data: dict[str, Any], current: str | None = None) -> str:
    name = str(data.get("name", current or "")).strip()
    if not name:
        raise ApiError(400, "validation_error", "Enter a name.", "name")
    return name


# ---- categories -----------------------------------------------------------------------------------------


def generate_category_key(name: str) -> str:
    """Internal key derived from the name: lowercase ASCII words joined by hyphens, starting with a letter.

    Unique among all categories, retired names included (a clash gets -2, -3, ...). The caller holds the
    transaction; the unique constraint on the key has the last word under concurrency.
    """
    plain = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
    base = re.sub(r"[^a-z0-9]+", "-", plain.lower()).strip("-")
    if not base or not base[0].isalpha():
        base = f"c-{base}".rstrip("-")
    base = base[:KEY_MAX].rstrip("-")
    taken = set(
        Category.objects.filter(internal_key__startswith=base[:40]).values_list("internal_key", flat=True)
    )
    candidate, number = base, 1
    while candidate in taken:
        number += 1
        suffix = f"-{number}"
        candidate = f"{base[: KEY_MAX - len(suffix)].rstrip('-')}{suffix}"
    return candidate


def create_category(request: HttpRequest, actor: User, data: dict[str, Any]) -> Category:
    """CR11 (B17.3): a category is a name plus its attributes. The key is derived, never sent."""
    require_action(actor, "items.manage")
    name = _name(data)
    specs = list(data.get("attributes") or [])
    seen: set[str] = set()
    for spec in specs:
        label = str(spec.get("name", "")).strip().lower()
        if label in seen:
            raise ApiError(400, "validation_error", "Attribute names must be different.", "attributes")
        seen.add(label)
    try:
        with transaction.atomic():
            if Category.objects.filter(name__iexact=name).exists():
                raise ApiError(409, "conflict", "That category name is already in use.", "name")
            key = generate_category_key(name)
            category = Category.objects.create(
                internal_key=key,
                name=name,
                is_active=data.get("is_active", True),
                display_order=_next_order(Category),
            )
            _record(request, actor, "category_created", "category", key, after=category_values(category))
            ensure_locked_attributes(category)
            for spec in specs:
                create_attribute(
                    request, actor, category.pk, {k: v for k, v in spec.items() if k != "internal_key"}
                )
    except IntegrityError:
        raise ApiError(409, "conflict", "That category name is already in use.", "name") from None
    return category


def update_category(request: HttpRequest, actor: User, category_id: int, data: dict[str, Any]) -> Category:
    require_action(actor, "items.manage")
    if not data:
        raise ApiError(400, "validation_error", "Send a name or is_active to change.")
    if "attributes" in data:
        raise ApiError(
            400, "validation_error", "Change attributes through the attribute endpoints.", "attributes"
        )
    with transaction.atomic():
        category = Category.objects.select_for_update().filter(pk=category_id).first()
        if category is None:
            raise ApiError(404, "not_found", "No such category.")
        before = category_values(category)
        if "name" in data:
            name = _name(data)
            if Category.objects.filter(name__iexact=name).exclude(pk=category.pk).exists():
                raise ApiError(409, "conflict", "That category name is already in use.", "name")
            category.name = name
        if "is_active" in data:
            category.is_active = data["is_active"]
        category.save()
        _record(
            request,
            actor,
            "category_updated",
            "category",
            category.internal_key,
            before=before,
            after=category_values(category),
        )
    return category


def reorder_categories(request: HttpRequest, actor: User, ids: list[int]) -> list[Category]:
    """`ids` must name every category exactly once, in the new order."""
    require_action(actor, "items.manage")
    with transaction.atomic():
        rows = {c.pk: c for c in Category.objects.select_for_update().order_by("pk")}
        if sorted(ids) != sorted(rows) or len(set(ids)) != len(ids):
            raise ApiError(400, "validation_error", "List every category exactly once.", "ids")
        before = {rows[i].internal_key: rows[i].display_order for i in ids}
        for position, pk in enumerate(ids, start=1):
            rows[pk].display_order = position
            rows[pk].save(update_fields=["display_order"])
        _record(
            request,
            actor,
            "categories_reordered",
            "category",
            "all",
            before=before,
            after={rows[i].internal_key: rows[i].display_order for i in ids},
        )
    return [rows[i] for i in ids]


# ---- attributes -----------------------------------------------------------------------------------------


def _clean_options(data_type: str, options: Any) -> list[str]:
    if data_type not in SELECT_TYPES:
        if options:
            raise ApiError(400, "validation_error", "Only select attributes have options.", "options")
        return []
    cleaned = [str(o).strip() for o in (options or []) if str(o).strip()]
    if not cleaned:
        raise ApiError(400, "validation_error", "List at least one option.", "options")
    if len({o.lower() for o in cleaned}) != len(cleaned):
        raise ApiError(400, "validation_error", "Options must be different from each other.", "options")
    if any(len(o) > TEXT_MAX for o in cleaned):
        raise ApiError(400, "validation_error", f"Use at most {TEXT_MAX} characters per option.", "options")
    return cleaned


def create_attribute(request: HttpRequest, actor: User, category_id: int, data: dict[str, Any]) -> Attribute:
    require_action(actor, "items.manage")
    name = _name(data)
    key = data.get("internal_key")  # optional: generated from the name when omitted
    if key is not None and not ATTRIBUTE_KEY.match(str(key)):
        raise ApiError(
            400,
            "validation_error",
            "Use lowercase letters, digits and underscores, starting with a letter.",
            "internal_key",
        )
    if str(key or "") in LOCKED_KEYS or name.casefold() in {
        label.casefold() for label in LOCKED_LABELS.values()
    }:
        raise ApiError(409, "conflict", "Name and Brand are built into every category already.", "name")
    data_type = data.get("data_type")
    if data_type not in AttributeDataType.values:
        raise ApiError(400, "validation_error", "Choose a data type.", "data_type")
    options = _clean_options(data_type, data.get("options"))
    unit = _display_text(data, "unit", UNIT_MAX)
    help_text = _display_text(data, "help_text", HELP_MAX)
    try:
        with transaction.atomic():
            category = Category.objects.select_for_update().filter(pk=category_id).first()
            if category is None:
                raise ApiError(404, "not_found", "No such category.")
            if key is None:
                key = generate_attribute_key(category, name)
            elif category.attributes.filter(internal_key=key).exists():
                raise IntegrityError
            attribute = Attribute.objects.create(
                category=category,
                internal_key=key,
                name=name,
                data_type=data_type,
                options=options,
                required=data.get("required", False),
                is_active=data.get("is_active", True),
                display_order=_next_order(Attribute, category=category),
                unit=unit,
                help_text=help_text,
                is_searchable=data.get("is_searchable", False),
                show_in_list=data.get("show_in_list", False),
            )
            _record(
                request,
                actor,
                "attribute_created",
                "attribute",
                f"{category.internal_key}.{key}",
                after=attribute_values(attribute),
            )
    except IntegrityError:
        raise ApiError(
            409, "conflict", "That internal key is already used in this category.", "internal_key"
        ) from None
    return attribute


def _options_in_use(attribute: Attribute, removed: list[str]) -> dict[str, int]:
    """How many items hold each removed option of a select or multiselect attribute (B13.5)."""
    from inventory.models import Item  # local: items import this module

    counts: dict[str, int] = {}
    for option in removed:
        value: Any = [option] if attribute.data_type == AttributeDataType.MULTISELECT else option
        found = Item.objects.filter(
            category_id=attribute.category_id, dynamic_attributes__contains={attribute.internal_key: value}
        ).count()
        if found:
            counts[option] = found
    return counts


def _refuse_weakening(attribute: Attribute, data: dict[str, Any]) -> None:
    """B18.1: a locked attribute keeps its label, stays required and active and has no options.

    Sending the value it already has is fine; display settings (unit, help text, searchable, shown in
    lists) may change.
    """
    same = {"name": attribute.name, "required": True, "is_active": True, "options": []}
    for field, current in same.items():
        if field in data and data[field] != current:
            raise ApiError(400, "validation_error", LOCKED_MESSAGE, field)


def update_attribute(
    request: HttpRequest, actor: User, category_id: int, attribute_id: int, data: dict[str, Any]
) -> Attribute:
    require_action(actor, "items.manage")
    if not data:
        raise ApiError(400, "validation_error", "Send at least one field to change.")
    for fixed in ("internal_key", "data_type"):
        if fixed in data:
            raise ApiError(
                400, "validation_error", f"The {fixed.replace('_', ' ')} cannot be changed.", fixed
            )
    with transaction.atomic():
        attribute = (
            Attribute.objects.select_for_update()
            .select_related("category")
            .filter(pk=attribute_id, category_id=category_id)
            .first()
        )
        if attribute is None:
            raise ApiError(404, "not_found", "No such attribute.")
        before = attribute_values(attribute)
        if attribute.locked_role:
            _refuse_weakening(attribute, data)
        if "name" in data:
            attribute.name = _name(data)
            if not attribute.locked_role and attribute.name.casefold() in {
                label.casefold() for label in LOCKED_LABELS.values()
            }:  # the same rule as create: Name and Brand are built in
                raise ApiError(
                    409, "conflict", "Name and Brand are built into every category already.", "name"
                )
        if "options" in data:
            new_options = _clean_options(attribute.data_type, data["options"])
            gone = [o for o in attribute.options if o not in new_options]
            in_use = _options_in_use(attribute, gone) if gone else {}
            if in_use:  # B13.5: an option items still hold cannot be removed; adding options is always fine
                detail = ", ".join(f"{option} ({count})" for option, count in in_use.items())
                total = sum(in_use.values())
                raise ApiError(
                    409,
                    "conflict",
                    f"{total} item{'s' if total != 1 else ''} still use options you removed: {detail}. "
                    "Change those items first.",
                    "options",
                )
            attribute.options = new_options
        for flag in ("required", "is_active", "is_searchable", "show_in_list"):
            if flag in data:
                setattr(attribute, flag, data[flag])
        if "unit" in data:
            attribute.unit = _display_text(data, "unit", UNIT_MAX)
        if "help_text" in data:
            attribute.help_text = _display_text(data, "help_text", HELP_MAX)
        attribute.save()
        _record(
            request,
            actor,
            "attribute_updated",
            "attribute",
            f"{attribute.category.internal_key}.{attribute.internal_key}",
            before=before,
            after=attribute_values(attribute),
        )
    return attribute


def reorder_attributes(
    request: HttpRequest, actor: User, category_id: int, ids: list[int]
) -> list[Attribute]:
    require_action(actor, "items.manage")
    with transaction.atomic():
        category = Category.objects.select_for_update().filter(pk=category_id).first()
        if category is None:
            raise ApiError(404, "not_found", "No such category.")
        rows = {a.pk: a for a in category.attributes.select_for_update().order_by("pk")}
        if sorted(ids) != sorted(rows) or len(set(ids)) != len(ids):
            raise ApiError(
                400, "validation_error", "List every attribute of the category exactly once.", "ids"
            )
        before = {rows[i].internal_key: rows[i].display_order for i in ids}
        for position, pk in enumerate(ids, start=1):
            rows[pk].display_order = position
            rows[pk].save(update_fields=["display_order"])
        _record(
            request,
            actor,
            "attributes_reordered",
            "category",
            category.internal_key,
            before=before,
            after={rows[i].internal_key: rows[i].display_order for i in ids},
        )
    return [rows[i] for i in ids]


# ---- item attribute values ------------------------------------------------------------------------------


def _check_date(value: Any) -> str:
    """ISO 8601 calendar date YYYY-MM-DD, a real day (no 2026-02-30). Stored as the same text."""
    if isinstance(value, str) and ISO_DATE.match(value.strip()):
        try:
            return date.fromisoformat(value.strip()).isoformat()
        except ValueError:
            pass
    raise ValueError("Enter a date as YYYY-MM-DD.")


def _check_value(attribute: Attribute, value: Any) -> Any:
    kind = attribute.data_type
    if kind == AttributeDataType.TEXT and isinstance(value, str) and value.strip():
        if len(value.strip()) > TEXT_MAX:
            raise ValueError(f"Use at most {TEXT_MAX} characters.")
        return value.strip()
    if kind == AttributeDataType.NUMBER and isinstance(value, int) and not isinstance(value, bool):
        return value
    if (
        kind == AttributeDataType.DECIMAL
        and not isinstance(value, bool)
        and isinstance(value, int | float | str)
    ):
        try:
            number = Decimal(str(value))
        except ArithmeticError:
            raise ValueError("Enter a number.") from None
        if number.is_finite():
            return str(number)  # JSON keeps it exact as text
    if kind == AttributeDataType.BOOLEAN and isinstance(value, bool):
        return value
    if kind == AttributeDataType.DATE:
        return _check_date(value)
    if kind == AttributeDataType.SELECT and value in attribute.options:
        return value
    multi_ok = (
        kind == AttributeDataType.MULTISELECT
        and isinstance(value, list)
        and value
        and all(v in attribute.options for v in value)
        and len(set(value)) == len(value)
    )
    if multi_ok:
        return list(value)
    if kind in SELECT_TYPES:
        raise ValueError("Choose from the listed options.")
    raise ValueError(f"Enter a valid {kind}.")


def validate_attribute_values(
    category: Category, values: Any, existing: dict[str, Any] | None = None
) -> dict[str, Any]:
    """Check item attribute values against the category schema. Empty values are dropped.

    Unknown keys and inactive attributes are refused, except that an inactive attribute's value may be sent
    back unchanged (the stored value is kept). Required-ness is checked on activation (`missing_required`).
    """
    if not isinstance(values, dict):
        raise ValidationError({"dynamic_attributes": ["Send the attributes as an object."]})
    schema = {a.internal_key: a for a in category.attributes.all()}
    kept = existing or {}
    errors: dict[str, list[str]] = {}
    clean: dict[str, Any] = {}
    for key, value in values.items():
        attribute = schema.get(key)
        if attribute is None:
            errors[key] = ["This is not an attribute of this category."]
        elif not attribute.is_active and kept.get(key) != value:
            errors[key] = ["This attribute is deactivated."]
        elif value is None or value == "" or value == []:
            continue
        else:
            try:
                clean[key] = value if not attribute.is_active else _check_value(attribute, value)
            except ValueError as exc:
                errors[key] = [str(exc)]
    if errors:
        raise ValidationError({"dynamic_attributes": errors})
    return clean


def missing_required(category: Category, values: dict[str, Any]) -> dict[str, list[str]]:
    return {
        a.internal_key: ["This attribute is needed to activate the item."]
        for a in category.attributes.filter(required=True, is_active=True)
        if a.internal_key not in values
    }


# ---- Name and Brand: the built-in attributes of every category (B18.1, CR18) -----------------------------


def ensure_locked_attributes(category: Category) -> None:
    """Give the category its two locked attributes if it lacks them. Idempotent and safe to call concurrently.

    A plain text (or select) attribute that already uses the key `name` or `brand` is adopted: made text,
    required, active and locked, so its stored values keep working. An attribute of another type under the key
    is renamed `<key>_old` (the item values move with it) to free the key. New ones come first in the order.
    """
    if category.attributes.filter(locked_role__in=LOCKED_KEYS).count() == len(LOCKED_KEYS):
        return
    from inventory.models import Item  # local: items import this module

    with transaction.atomic():
        Category.objects.select_for_update().get(pk=category.pk)
        have = set(category.attributes.exclude(locked_role="").values_list("locked_role", flat=True))
        first = (
            category.attributes.order_by("display_order").values_list("display_order", flat=True).first() or 1
        )
        for index, key in enumerate(k for k in LOCKED_KEYS if k not in have):
            order = first - len(LOCKED_KEYS) + index
            clash = category.attributes.filter(internal_key=key).first()
            if clash is not None and clash.data_type in (AttributeDataType.TEXT, AttributeDataType.SELECT):
                clash.name, clash.data_type, clash.options = LOCKED_LABELS[key], AttributeDataType.TEXT, []
                clash.required, clash.is_active, clash.locked_role = True, True, key
                clash.is_searchable = True
                clash.display_order = order
                clash.save()
                continue
            if clash is not None:
                moved = f"{key}_old"
                while category.attributes.filter(internal_key=moved).exists():
                    moved += "_"
                clash.internal_key = moved
                clash.save(update_fields=["internal_key"])
                for item in Item.objects.filter(category=category, dynamic_attributes__has_key=key):
                    values = dict(item.dynamic_attributes)
                    values[moved] = values.pop(key)
                    Item.objects.filter(pk=item.pk).update(dynamic_attributes=values)
            Attribute.objects.create(
                category=category,
                internal_key=key,
                name=LOCKED_LABELS[key],
                data_type=AttributeDataType.TEXT,
                required=True,
                is_active=True,
                display_order=order,
                is_searchable=True,
                show_in_list=True,
                locked_role=key,
            )


def require_locked_values(category: Category, values: dict[str, Any]) -> None:
    """Name and Brand must be typed (text, not blank) on every item write that sends attribute values."""
    errors = {
        key: [f"Enter the {LOCKED_LABELS[key].lower()}."]
        for key in LOCKED_KEYS
        if not str(values.get(key) or "").strip()
    }
    if errors:
        raise ValidationError({"dynamic_attributes": errors})


def display_name(name: str, brand: str | None) -> str:
    """The item name with its brand, "Dell Latitude 5420" (not repeated if the name starts with it)."""
    brand = (brand or "").strip()
    if not brand or name.casefold().startswith(brand.casefold()):
        return name
    return f"{brand} {name}"

"""Item search and attribute filters (B13.13; CR1).

Query parameters of `GET /items/` (and `/costed-items/`, the warehouse summary and the public catalogue):

- `q`: text found in the SKU, the name, the search keywords, or the value of any SEARCHABLE attribute
  (a brand is an ordinary attribute now, B14.3).
- `category_id`, `status`.
- `attr[key]=value`, on an attribute with `is_searchable` set. The meaning depends on its data type:
  text: equals, any letter case; number, decimal, date: equals, or `attr[key][min]` and/or `attr[key][max]`
  (inclusive); boolean: `true` or `false`; select: one of the values (the parameter may repeat);
  multiselect: the item holds EVERY value given (the parameter may repeat).
  A key that is unknown, not searchable, or whose type differs between categories (send `category_id`) is a
  400 naming the parameter. Equals, select and multiselect use JSONB containment, which the GIN index
  `items_dynamic_attrs_gin` serves (ERD s5).

The key goes into the query only through `KeyTextTransform` / containment values, never into SQL text.
"""

import re
from collections.abc import Mapping
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any

from django.db.models import Case, DecimalField, Q, QuerySet, TextField, Value, When
from django.db.models.fields.json import KeyTextTransform
from django.db.models.functions import Cast
from rest_framework.exceptions import ValidationError

from inventory.models import Attribute, AttributeDataType, Item

PARAM = re.compile(r"^attr\[([A-Za-z0-9_]{1,50})\](?:\[(min|max)\])?$")
NUMERIC_TEXT = r"^-?[0-9]+(\.[0-9]+)?$"
RANGED = (AttributeDataType.NUMBER, AttributeDataType.DECIMAL, AttributeDataType.DATE)
MAX_FILTERS = 10


def _bad(param: str, message: str) -> ValidationError:
    return ValidationError({param: [message]})


def _number(param: str, raw: str) -> Decimal:
    try:
        value = Decimal(raw.strip())
    except InvalidOperation:
        raise _bad(param, "Enter a number.") from None
    if not value.is_finite() or abs(value) >= Decimal(10) ** 15:
        raise _bad(param, "Enter a number.")
    return value


def _date(param: str, raw: str) -> str:
    try:
        return date.fromisoformat(raw.strip()).isoformat()
    except ValueError:
        raise _bad(param, "Use a date as YYYY-MM-DD.") from None


def _json_number(value: Decimal) -> int | float:
    return int(value) if value == value.to_integral_value() else float(value)


def _kind_of(key: str, category_id: int | None, param: str) -> str:
    rows = Attribute.objects.filter(internal_key=key, is_searchable=True)
    if category_id is not None:
        rows = rows.filter(category_id=category_id)
    kinds = set(rows.values_list("data_type", flat=True))
    if not kinds:
        raise _bad(param, "This is not a searchable attribute.")
    if len(kinds) > 1:
        raise _bad(param, "This key has different types in different categories: send category_id too.")
    return kinds.pop()


def _text_alias(qs: QuerySet[Item], key: str, alias: str) -> QuerySet[Item]:
    """Annotate the attribute value as text under a generated alias (the key never becomes a lookup name)."""
    if alias in qs.query.annotations:
        return qs
    return qs.annotate(**{alias: Cast(KeyTextTransform(key, "dynamic_attributes"), TextField())})


def _range(qs: QuerySet[Item], key: str, alias: str, kind: str, low: Any, high: Any) -> QuerySet[Item]:
    qs = _text_alias(qs, key, alias)
    if kind == AttributeDataType.DATE:  # ISO dates sort as text
        if low is not None:
            qs = qs.filter(**{f"{alias}__gte": low})
        if high is not None:
            qs = qs.filter(**{f"{alias}__lte": high})
        return qs
    num = f"{alias}_num"
    guarded = Case(  # a guarded cast never errors on text that is not a number
        When(
            Q(**{f"{alias}__regex": NUMERIC_TEXT}),
            then=Cast(alias, DecimalField(max_digits=30, decimal_places=10)),
        ),
        default=Value(None),
        output_field=DecimalField(max_digits=30, decimal_places=10),
    )
    qs = qs.annotate(**{num: guarded})
    if low is not None:
        qs = qs.filter(**{f"{num}__gte": low})
    if high is not None:
        qs = qs.filter(**{f"{num}__lte": high})
    return qs


def parse_filters(query: Mapping[str, Any], category_id: int | None) -> list[tuple[str, str, str, list[str]]]:
    """(key, bound, param, values) for each `attr[...]` parameter; `bound` is "", "min" or "max"."""
    found: list[tuple[str, str, str, list[str]]] = []
    getlist = getattr(query, "getlist", None)
    for param in query:
        match = PARAM.match(param)
        if param.startswith("attr") and match is None:
            raise _bad(param, "Use attr[key], attr[key][min] or attr[key][max].")
        if match is None:
            continue
        values = getlist(param) if getlist else [query[param]]
        found.append((match.group(1), match.group(2) or "", param, [str(v) for v in values]))
    if len(found) > MAX_FILTERS:
        raise _bad("attr", f"At most {MAX_FILTERS} attribute filters.")
    return found


def apply_attribute_filters(
    qs: QuerySet[Item], query: Mapping[str, Any], category_id: int | None
) -> QuerySet[Item]:
    ranges: dict[str, dict[str, Any]] = {}
    aliases: dict[str, str] = {}
    for key, bound, param, values in parse_filters(query, category_id):
        kind = _kind_of(key, category_id, param)
        if bound:
            if kind not in RANGED:
                raise _bad(param, "A range needs a number, decimal or date attribute.")
            raw = values[-1]
            ranges.setdefault(key, {"kind": kind})[bound] = (
                _date(param, raw) if kind == "date" else _number(param, raw)
            )
            continue
        if kind in (AttributeDataType.NUMBER, AttributeDataType.DECIMAL):
            numbers = [_number(param, v) for v in values]
            if kind == AttributeDataType.NUMBER:
                qs = qs.filter(_any(key, [_json_number(n) for n in numbers]))
            else:  # decimals are stored as exact strings (OQ-49)
                qs = qs.filter(_any(key, [str(n) for n in numbers]))
        elif kind == AttributeDataType.DATE:
            qs = qs.filter(_any(key, [_date(param, v) for v in values]))
        elif kind == AttributeDataType.BOOLEAN:
            flags = {v.lower() for v in values}
            if not flags <= {"true", "false"} or len(flags) != 1:
                raise _bad(param, "Use true or false.")
            qs = qs.filter(dynamic_attributes__contains={key: flags == {"true"}})
        elif kind == AttributeDataType.MULTISELECT:
            qs = qs.filter(dynamic_attributes__contains={key: values})
        elif kind == AttributeDataType.SELECT:
            qs = qs.filter(_any(key, values))
        else:  # text: equals, any letter case
            alias = f"attr_{len(aliases)}"
            aliases[key] = alias
            qs = _text_alias(qs, key, alias).filter(**{f"{alias}__iexact": values[-1]})
    for key, bounds in ranges.items():
        alias = f"range_{len(aliases)}"
        aliases[key] = alias
        qs = _range(qs, key, alias, bounds["kind"], bounds.get("min"), bounds.get("max"))
    return qs


def _any(key: str, values: list[Any]) -> Q:
    q = Q()
    for value in values:
        q |= Q(dynamic_attributes__contains={key: value})
    return q


def text_search(qs: QuerySet[Item], text: str) -> QuerySet[Item]:
    """SKU, name, keywords and the value of every searchable attribute, any letter case."""
    text = text.strip()
    if not text:
        return qs
    match = Q(name__icontains=text) | Q(sku__icontains=text) | Q(search_keywords__icontains=text)
    keys = sorted(set(Attribute.objects.filter(is_searchable=True).values_list("internal_key", flat=True)))
    for index, key in enumerate(keys):
        alias = f"q_{index}"
        qs = _text_alias(qs, key, alias)
        match |= Q(**{f"{alias}__icontains": text})
    return qs.filter(match)

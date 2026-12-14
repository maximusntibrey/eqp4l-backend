"""B12.1: the CR2 matrix (PERMISSION_TABLE.md section A) is encoded cell by cell in roles/permissions.py.

The table is parsed from the document, so a cell and the code cannot drift apart. Row to action mapping is
written here from the table's Code column, not derived from the code under test.
"""

import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from accounts.models import User
from roles.models import UserPermission
from roles.permissions import ACTIONS, ROLE_ACTIONS, can_act_in, effective_actions, has_action

pytestmark = pytest.mark.django_db
TABLE = Path(__file__).resolve().parent.parent / "docs" / "design" / "PERMISSION_TABLE.md"
ROLE_COLUMNS = {
    "SA": "super_admin",
    "WA": "warehouse_admin",
    "BA": "branch_admin",
    "FS": "front_staff",
    "CW": "central_warehouse",
}
# M-row -> actions whose holders are the roles with a non-N cell. mode "full" = only cells that start with
# Y or "all" (the scope word "own branch" does not make a role hold the all-ranges action).
ROW_ACTIONS: dict[str, tuple[list[str], str]] = {
    "M1": (["items.manage"], "any"),
    "M2": (["prices.manage"], "any"),
    "M3": (["items.view"], "any"),
    "M4": (["prices.view_all_ranges"], "full"),
    "M5": (["stock.view", "stock.lookup_other_branches"], "any"),
    "M6": (["warehouse.view"], "any"),
    "M7": (["goods_receipts.manage"], "any"),
    "M8": (["warehouse.adjust"], "any"),
    "M9": (["dispatches.create"], "any"),
    "M10": (["transfers.branch_to_branch"], "any"),
    "M11": (["dispatches.receive"], "any"),
    "M12": (["sales.record"], "any"),
    "M13": (["sales.record"], "any"),
    "M14": (["receipts.download"], "any"),
    "M15": (["sales.cancel"], "any"),
    "M16": (["reports.sales"], "any"),
    "M17": (["reports.stock"], "any"),
    "M18": (["price_requests.submit"], "any"),
    "M19": (["price_requests.decide"], "any"),
    "M20": (["price_requests.view"], "any"),
    "M21": (["activity.view"], "any"),
    "M22": (["sales.record"], "any"),
    "M24": (["working_branch.select"], "any"),
    "M25": (["customers.view"], "any"),
    "M26": (["customers.edit"], "any"),
    "M27": (["adjustments.request"], "any"),
    "M28": (["adjustments.approve"], "any"),
}
RULE_ONLY = {"M23"}  # self-approval is a rule, not an action


def matrix() -> dict[str, dict[str, str]]:
    section_a = TABLE.read_text(encoding="utf-8").split("## B. Built-state matrix")[0]
    rows: dict[str, dict[str, str]] = {}
    for line in section_a.splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) >= 8 and re.fullmatch(r"M\d+", cells[0]):
            rows[cells[0]] = dict(zip(ROLE_COLUMNS, cells[2:7], strict=True))
    return rows


def holds(cell: str, mode: str) -> bool:
    if cell.lower().startswith("n"):
        return False
    return mode == "any" or cell.startswith("Y") or cell.lower().startswith("all")


def test_the_table_has_every_row_from_m1_to_m28() -> None:
    assert list(matrix()) == [f"M{i}" for i in range(1, 29)]
    assert set(ROW_ACTIONS) | RULE_ONLY == set(matrix())


@pytest.mark.parametrize("row", sorted(ROW_ACTIONS, key=lambda r: int(str(r)[1:])))
def test_every_matrix_cell_is_encoded(row: str) -> None:
    """A role holds the row's action exactly when its cell is not N (M4: only the all-ranges cells)."""
    actions, mode = ROW_ACTIONS[row]
    cells = matrix()[row]
    for action in actions:
        assert action in ACTIONS, action
        for short, role in ROLE_COLUMNS.items():
            if row == "M18" and short == "SA":
                assert action not in ROLE_ACTIONS[role]  # M18: the Super Admin does not submit
                continue
            assert (action in ROLE_ACTIONS[role]) == holds(cells[short], mode), (row, action, short)


def test_m23_self_approval_is_a_super_admin_rule_only() -> None:
    cells = matrix()["M23"]
    assert cells["SA"].startswith("Y") and all(cells[r].startswith("N") for r in ("WA", "BA", "FS", "CW"))


def test_every_role_action_is_a_listed_action_and_none_is_unused() -> None:
    listed = set(ACTIONS)
    assert len(ACTIONS) == len(listed) == 52  # 47 plus five services actions (BSV1.1)
    held = set().union(*ROLE_ACTIONS.values())
    assert held <= listed
    assert listed - held == set()  # every action is held by someone (SA at least)


def test_the_actions_list_equals_the_contract_enum_in_order() -> None:
    import yaml

    contract = Path(__file__).resolve().parent.parent / "docs" / "api" / "openapi.yaml"
    enum = yaml.safe_load(contract.read_text(encoding="utf-8"))["components"]["schemas"]["ActionPermission"][
        "enum"
    ]
    assert enum == ACTIONS


def test_super_admin_holds_everything_but_the_branch_admin_only_request_action(users: dict[str, Any]) -> None:
    assert set(effective_actions(users["sa"])) == set(ACTIONS) - {"price_requests.submit"}
    assert effective_actions(users["sa"]) == [a for a in ACTIONS if a != "price_requests.submit"]


# ---- the retired per-person grants (D12) --------------------------------------------------------


@pytest.mark.parametrize("key", ["wa", "ba", "fs", "cw"])
@pytest.mark.parametrize("code", ["receive_stock", "manage_prices", "discount"])
def test_per_person_grants_add_no_action_to_any_role(key: str, code: str, users: dict[str, Any]) -> None:
    before = effective_actions(users[key])
    UserPermission.objects.create(user=users[key], permission=code, granted_by=users["sa"])
    assert effective_actions(users[key]) == before


def test_front_staff_and_branch_admin_cannot_hold_the_price_or_receipt_actions(
    users: dict[str, Any],
) -> None:
    for code in ("manage_prices", "receive_stock"):
        for key in ("ba", "fs"):
            UserPermission.objects.create(user=users[key], permission=code, granted_by=users["sa"])
    assert not has_action(users["fs"], "prices.manage") and not has_action(users["fs"], "dispatches.receive")
    assert not has_action(users["ba"], "prices.manage")
    assert has_action(users["ba"], "dispatches.receive")  # by role (M11), not by grant


def test_front_staff_have_no_dispatch_or_warehouse_read_actions(users: dict[str, Any]) -> None:
    fs = set(effective_actions(users["fs"]))
    assert not fs & {"dispatches.view", "warehouse.view", "dispatches.create", "goods_receipts.view"}
    assert "dispatches.waiting" in fs  # the own branch's waiting list stays (rows 30)


def test_warehouse_admin_holds_the_price_range_action_by_role(users: dict[str, Any]) -> None:
    assert has_action(users["wa"], "prices.manage") and has_action(users["wa"], "prices.view_all_ranges")
    assert not has_action(users["ba"], "prices.view_all_ranges")


def test_cost_actions_stay_with_super_admin_and_warehouse_admin(users: dict[str, Any]) -> None:
    for key in ("ba", "fs", "cw"):
        assert not has_action(users[key], "items.view_cost")
    assert has_action(users["sa"], "items.view_cost") and has_action(users["wa"], "items.view_cost")


# ---- central_warehouse: the warehouse side of WA over every warehouse (D10, OQ-52) -----------------------


def test_central_warehouse_acts_in_every_warehouse_and_never_in_a_branch(
    users: dict[str, Any], locations: dict[str, Any]
) -> None:
    from branches.models import Location, LocationKind

    second = Location.objects.create(kind=LocationKind.WAREHOUSE, code="WH9", name="Warehouse 9")
    cw = users["cw"]
    assert can_act_in(cw, locations["wh"], {}) and can_act_in(cw, second, {})
    assert not can_act_in(cw, locations["a"], {}) and not can_act_in(cw, locations["b"], {})
    Location.objects.filter(pk=second.pk).update(is_active=False)
    second.refresh_from_db()
    assert not can_act_in(cw, second, {})  # an inactive warehouse is never acted in


def test_central_warehouse_holds_no_selling_user_management_or_cost_action(users: dict[str, Any]) -> None:
    cw = set(effective_actions(users["cw"]))
    assert not cw & {
        "sales.record",
        "sales.cancel",
        "users.manage",
        "users.view",
        "branches.manage",
        "items.view_cost",
        "items.manage",
        "prices.manage",
        "activity.view",
        "dashboard.view",
        "dispatches.receive",
    }
    assert {"goods_receipts.manage", "dispatches.create", "warehouse.adjust", "warehouse.view"} <= cw


def test_other_roles_are_not_widened_by_the_central_warehouse_rule(
    users: dict[str, Any], locations: dict[str, Any], make_user: Callable[..., Any]
) -> None:
    assert not can_act_in(users["wa"], locations["a"], {})
    assert not can_act_in(users["ba"], locations["wh"], {})
    assert not can_act_in(users["fs"], locations["wh"], {})
    assert isinstance(users["cw"], User)

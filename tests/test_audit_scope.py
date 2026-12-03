"""B14.1 (CR4): the audit log is scoped by the ACTING user, in the query.

SA sees everything. WA sees events by users in the warehouse scope (including their item, category and price
events, which have no location). BA sees events by users of the own branch. Front Staff and
central_warehouse get 403 on every audit surface. The log is read-only for everyone.
"""

import csv
import io
from collections.abc import Callable
from typing import Any

import pytest
from django.test import RequestFactory

from audit.models import AuditEvent
from audit.services import record_event
from branches.models import Location, LocationKind
from config.append_only import AppendOnlyError
from tests.api import call, client_as

LOG = "/api/v1/activity-log/"
EXPORT = "/api/v1/activity-log/export/"
pytestmark = pytest.mark.django_db


@pytest.fixture
def world(users: dict[str, Any], locations: dict[str, Any], make_user: Callable[..., Any]) -> dict[str, Any]:
    """One event per actor kind and place; each action name says who did it and where."""
    locations["wh2"] = Location.objects.create(
        kind=LocationKind.WAREHOUSE, code="WH2", name="Second Warehouse"
    )
    extra = {
        "wa2": make_user("warehouse_admin", "wh"),  # a second admin of the same warehouse
        "wa_other": make_user("warehouse_admin", "wh2"),
        "ba_b": make_user("branch_admin", "b"),
        "ba2": make_user("branch_admin", "a"),  # a second admin of branch A
        "fs2": make_user("front_staff"),
    }
    u = {**users, **locations, **extra}  # users and places share one dict: "a" is a place, "ba" a user
    spec: list[tuple[str, str | None, str | None]] = [
        # (action, actor key, location key)
        ("sa_at_a", "sa", "a"),
        ("sa_item", "sa", None),
        ("wa_item", "wa", None),  # item/category/price events have no location
        ("wa_receipt", "wa", "wh"),
        ("wa2_item", "wa2", None),
        ("wa_other_item", "wa_other", None),
        ("wa_other_receipt", "wa_other", "wh2"),
        ("cw_at_wh", "cw", "wh"),
        ("cw_at_wh2", "cw", "wh2"),
        ("ba_sale", "ba", "a"),
        ("ba2_sale", "ba2", "a"),
        ("ba_b_sale", "ba_b", "b"),
        ("fs_sale_a", "fs", "a"),
        ("fs_sale_b", "fs2", "b"),
        ("system_event", None, "a"),
    ]
    for action, actor, place in spec:
        record_event(action, actor=u[actor] if actor else None, location=u[place] if place else None)
    return u


def actions_list(user: Any) -> list[dict[str, Any]]:
    response = call(client_as(user), "GET", LOG, {"page_size": 100})
    assert response.status_code == 200, response.content
    return list(response.json()["results"])


def actions(response: Any) -> set[str]:
    assert response.status_code == 200, response.content
    return {r["action"] for r in response.json()["results"]}


def own(names: set[str]) -> set[str]:
    """Only the events this test wrote (login events and the like are ignored)."""
    return {n for n in names if n in WORLD_ACTIONS or n.startswith(("legacy_", "probe"))}


def mine(world: dict[str, Any], key: str, **params: Any) -> set[str]:
    return own(actions(call(client_as(world[key]), "GET", LOG, params or None)))


WORLD_ACTIONS = {
    "sa_at_a", "sa_item", "wa_item", "wa_receipt", "wa2_item", "wa_other_item", "wa_other_receipt",
    "cw_at_wh", "cw_at_wh2", "ba_sale", "ba2_sale", "ba_b_sale", "fs_sale_a", "fs_sale_b", "system_event",
}  # fmt: skip


# ---- who sees what -------------------------------------------------------------------------------------


def test_super_admin_sees_every_event(world: dict[str, Any]) -> None:
    assert own(mine(world, "sa")) == WORLD_ACTIONS


def test_warehouse_admin_sees_events_by_users_of_the_own_warehouse_including_item_events(
    world: dict[str, Any],
) -> None:
    assert own(mine(world, "wa")) == {"wa_item", "wa_receipt", "wa2_item", "cw_at_wh"}
    assert own(mine(world, "wa_other")) == {"wa_other_item", "wa_other_receipt", "cw_at_wh2"}


def test_warehouse_admin_does_not_see_super_admin_branch_or_system_events(world: dict[str, Any]) -> None:
    seen = own(mine(world, "wa"))
    assert not seen & {"sa_at_a", "sa_item", "ba_sale", "fs_sale_a", "system_event", "wa_other_item"}


def test_branch_admin_sees_events_by_users_of_the_own_branch_and_super_admin_actions_at_it(
    world: dict[str, Any],
) -> None:
    """B14.21 (owner OQ-53): an SA action at the branch is visible to that branch's Branch Admin."""
    assert own(mine(world, "ba")) == {"ba_sale", "ba2_sale", "fs_sale_a", "sa_at_a"}
    assert own(mine(world, "ba_b")) == {"ba_b_sale", "fs_sale_b"}  # the SA never acted at B


def test_branch_admin_never_sees_super_admin_internal_warehouse_or_system_events(
    world: dict[str, Any],
) -> None:
    seen = own(mine(world, "ba"))
    assert not seen & {"sa_item", "system_event", "wa_item", "wa_receipt", "ba_b_sale", "fs_sale_b"}


def test_super_admin_internal_events_stay_hidden_from_the_branch_admin(
    world: dict[str, Any], locations: dict[str, Any], make_user: Any
) -> None:
    """Choosing a working branch, logging in, and the administration of Super Admins are SA-internal."""
    sa = world["sa"]
    record_event("working_branch_switched", actor=sa, location=locations["a"], target_type="location")
    record_event(
        "login_success", actor=sa, location=locations["a"], target_type="user", target_ref=sa.login_id
    )
    other_sa = make_user("super_admin")
    record_event("user_updated", actor=sa, target_type="user", target_ref=other_sa.login_id)  # another SA
    record_event(
        "user_updated", actor=sa, target_type="user", target_ref=world["ba"].login_id
    )  # the branch's user
    record_event(
        "user_updated", actor=sa, target_type="user", target_ref=world["wa"].login_id
    )  # a warehouse user
    by_sa = [e for e in actions_list(world["ba"]) if e["user_login_id"] == sa.login_id]
    seen = {
        (e["action"], e["target_ref"])
        for e in by_sa
        if e["action"] in {"working_branch_switched", "login_success", "user_updated"}
    }
    assert seen == {("user_updated", world["ba"].login_id)}  # only the change to the branch's own user


def test_super_admin_actions_at_another_branch_or_in_a_warehouse_are_not_shown_to_this_branch(
    world: dict[str, Any], locations: dict[str, Any]
) -> None:
    record_event("sa_stock_at_b", actor=world["sa"], location=locations["b"])
    record_event("sa_stock_at_wh", actor=world["sa"], location=locations["wh"])
    assert not {"sa_stock_at_b", "sa_stock_at_wh"} & {e["action"] for e in actions_list(world["ba"])}
    assert "sa_stock_at_b" in {e["action"] for e in actions_list(world["ba_b"])}
    assert "sa_stock_at_wh" not in {e["action"] for e in actions_list(world["wa"])}  # WA scope is unchanged


def test_front_staff_still_see_nothing_of_it(world: dict[str, Any]) -> None:
    assert call(client_as(world["fs"]), "GET", LOG).status_code == 403


def test_a_front_staff_member_is_counted_at_the_branch_where_they_worked(world: dict[str, Any]) -> None:
    events = {e.action: e for e in AuditEvent.objects.filter(action__startswith="fs_sale")}
    assert events["fs_sale_a"].actor_location_id == world["a"].pk
    assert events["fs_sale_b"].actor_location_id == world["b"].pk
    assert events["fs_sale_a"].actor_role == "front_staff" and events["fs_sale_b"].actor_role == "front_staff"


@pytest.mark.parametrize("key", ["fs", "cw"])
def test_front_staff_and_central_warehouse_are_refused_on_every_audit_surface(
    key: str, world: dict[str, Any]
) -> None:
    client = client_as(world[key])
    for url in (LOG, EXPORT, f"{LOG}?role=branch_admin", f"{LOG}?search=sale", f"{EXPORT}?action=ba_sale"):
        refused = call(client, "GET", url)
        assert refused.status_code == 403 and refused.json()["code"] == "permission_denied", url
    assert call(client, "GET", "/api/v1/dashboard/").status_code == 403  # the recent_activity widget
    me = call(client, "GET", "/api/v1/auth/me/").json()
    assert "activity.view" not in me["permissions"]
    assert all(link["key"] != "activity" for link in me["menu"] + me["home_links"])


def test_the_scope_holds_for_every_filter_and_for_the_export(world: dict[str, Any]) -> None:
    ba = client_as(world["ba"])
    sa_id = world["sa"].pk
    only_here = {e["action"] for e in call(ba, "GET", LOG, {"user_id": sa_id}).json()["results"]}
    assert only_here <= {"sa_at_a"}  # asking for the SA's events yields only those that touch this branch
    assert actions(call(ba, "GET", LOG, {"action": "wa_item"})) == set()
    assert actions(call(ba, "GET", LOG, {"search": "wa_"})) == set()  # search cannot widen it either
    assert own(actions(call(ba, "GET", LOG, {"search": "sale"}))) == {"ba_sale", "ba2_sale", "fs_sale_a"}
    assert own(actions(call(ba, "GET", LOG, {"role": "super_admin"}))) == {"sa_at_a"}
    assert call(ba, "GET", LOG, {"branch_id": world["b"].pk}).status_code == 403  # another branch: refused
    assert call(client_as(world["wa"]), "GET", LOG, {"branch_id": world["a"].pk}).status_code == 403
    rows = list(csv.DictReader(io.StringIO(call(ba, "GET", EXPORT).content.decode())))
    assert own({r["action"] for r in rows}) == {"ba_sale", "ba2_sale", "fs_sale_a", "sa_at_a"}
    wa_rows = list(csv.DictReader(io.StringIO(call(client_as(world["wa"]), "GET", EXPORT).content.decode())))
    assert own({r["action"] for r in wa_rows}) == {"wa_item", "wa_receipt", "wa2_item", "cw_at_wh"}


def test_the_dashboard_recent_activity_follows_the_same_scope(world: dict[str, Any]) -> None:
    ba = call(client_as(world["ba"]), "GET", "/api/v1/dashboard/").json()
    seen = own({e["action"] for e in ba["recent_activity"]})
    assert seen and seen <= {"ba_sale", "ba2_sale", "fs_sale_a", "sa_at_a"}
    wa = call(client_as(world["wa"]), "GET", "/api/v1/dashboard/").json()
    seen_wa = own({e["action"] for e in wa["recent_activity"]})
    assert seen_wa and seen_wa <= {"wa_item", "wa_receipt", "wa2_item", "cw_at_wh"}


# ---- the role (job type) filter -----------------------------------------------------------------------


def test_super_admin_filters_by_role_and_the_other_filters_still_combine(world: dict[str, Any]) -> None:
    sa = client_as(world["sa"])
    assert own(actions(call(sa, "GET", LOG, {"role": "branch_admin"}))) == {
        "ba_sale",
        "ba2_sale",
        "ba_b_sale",
    }
    assert own(actions(call(sa, "GET", LOG, {"role": "warehouse_admin"}))) == {
        "wa_item", "wa_receipt", "wa2_item", "wa_other_item", "wa_other_receipt"
    }  # fmt: skip
    assert own(actions(call(sa, "GET", LOG, {"role": "central_warehouse"}))) == {"cw_at_wh", "cw_at_wh2"}
    assert own(actions(call(sa, "GET", LOG, {"role": "front_staff"}))) == {"fs_sale_a", "fs_sale_b"}
    assert own(actions(call(sa, "GET", LOG, {"role": "super_admin"}))) >= {"sa_at_a", "sa_item"}
    assert own(actions(call(sa, "GET", LOG, {"role": "branch_admin", "branch_id": world["b"].pk}))) == {
        "ba_b_sale"
    }
    assert own(actions(call(sa, "GET", LOG, {"role": "branch_admin", "action": "ba_sale"}))) == {"ba_sale"}
    bad = call(sa, "GET", LOG, {"role": "janitor"})
    assert bad.status_code == 400 and bad.json()["errors"][0]["field"] == "role"
    exported = list(
        csv.DictReader(io.StringIO(call(sa, "GET", EXPORT, {"role": "central_warehouse"}).content.decode()))
    )
    assert {r["user_role"] for r in exported} == {"central_warehouse"} and len(exported) == 2


def test_the_role_filter_also_finds_events_written_before_the_role_was_stored(world: dict[str, Any]) -> None:
    """Pre-B14.1 rows have a blank actor_role: the actor's current role answers the filter."""
    AuditEvent.objects.create(
        actor=world["ba"], actor_login_id=world["ba"].login_id, action="legacy_blank_role"
    )
    found = actions(call(client_as(world["sa"]), "GET", LOG, {"role": "branch_admin"}))
    assert "legacy_blank_role" in found


# ---- rows written before the actor scope was stored ----------------------------------------------------


def test_events_without_a_stored_scope_fall_back_to_the_actors_current_place(world: dict[str, Any]) -> None:
    ba_a = world["ba"]
    AuditEvent.objects.create(actor=ba_a, actor_login_id=ba_a.login_id, action="legacy_ba")  # no location
    AuditEvent.objects.create(actor=world["wa"], actor_login_id="x", action="legacy_wa")
    AuditEvent.objects.create(  # front staff have no permanent place: the event's location is the place
        actor=world["fs"], actor_login_id=world["fs"].login_id, action="legacy_fs", location=world["a"]
    )
    AuditEvent.objects.create(actor=world["sa"], actor_login_id="sa", action="legacy_sa", location=world["a"])
    assert {"legacy_ba", "legacy_fs", "legacy_sa"} <= mine(world, "ba")  # legacy_sa: an SA action at branch A
    assert "legacy_wa" not in mine(world, "ba")
    assert "legacy_wa" in mine(world, "wa") and not {"legacy_ba", "legacy_fs", "legacy_sa"} & mine(
        world, "wa"
    )
    assert {"legacy_ba", "legacy_wa", "legacy_fs", "legacy_sa"} <= mine(world, "sa")


# ---- what record_event now stores -----------------------------------------------------------------------


def test_record_event_stores_the_acting_role_and_scope(
    world: dict[str, Any], locations: dict[str, Any]
) -> None:
    def stored(actor: Any, **kw: Any) -> AuditEvent:
        return record_event("probe", actor=actor, **kw)

    ba = stored(world["ba"], location=locations["a"])
    assert (ba.actor_role, ba.actor_location_id) == ("branch_admin", locations["a"].pk)
    wa = stored(world["wa"])
    assert (wa.actor_role, wa.actor_location_id) == ("warehouse_admin", locations["wh"].pk)
    sa = stored(world["sa"], location=locations["a"])
    assert (sa.actor_role, sa.actor_location_id) == ("super_admin", None)  # the SA belongs to no place
    cw = stored(world["cw"], location=locations["wh"])
    assert (cw.actor_role, cw.actor_location_id) == ("central_warehouse", locations["wh"].pk)
    nobody = stored(None, location=locations["a"])
    assert (nobody.actor_role, nobody.actor_location_id) == ("", None)
    explicit = record_event("probe", actor=world["ba"], actor_role="custom", location=locations["a"])
    assert explicit.actor_role == "custom"  # a caller that already knows the role keeps it


def test_a_front_staff_event_without_a_location_uses_the_working_branch_in_the_session(
    world: dict[str, Any], locations: dict[str, Any]
) -> None:
    request = RequestFactory().post("/x/")
    request.session = {"working_branch_id": locations["b"].pk}  # type: ignore[assignment]
    event = record_event("probe", request=request, actor=world["fs"])
    assert event.actor_location_id == locations["b"].pk
    request.session = {"working_branch_id": 999999}  # type: ignore[assignment]
    assert record_event("probe", request=request, actor=world["fs"]).actor_location_id is None
    assert record_event("probe", actor=world["fs"]).actor_location_id is None


# ---- read-only for everyone, including the Super Admin -----------------------------------------------


@pytest.mark.parametrize("method", ["post", "put", "patch", "delete"])
@pytest.mark.parametrize("key", ["sa", "wa", "ba", "fs", "cw"])
def test_no_role_can_write_to_the_log(method: str, key: str, world: dict[str, Any]) -> None:
    client = client_as(world[key])
    event = AuditEvent.objects.first()
    assert event is not None
    for url in (LOG, f"{LOG}{event.pk}/", EXPORT):
        response = call(client, method, url, {"action": "forged"})
        assert response.status_code in (403, 404, 405), (method, url, response.status_code)
    assert not AuditEvent.objects.filter(action="forged").exists()


def test_the_log_rows_cannot_be_changed_even_by_the_super_admin_in_code(world: dict[str, Any]) -> None:
    event = AuditEvent.objects.get(action="sa_at_a")
    with pytest.raises(AppendOnlyError):
        event.action = "edited"
        event.save()
    with pytest.raises(AppendOnlyError):
        AuditEvent.objects.filter(pk=event.pk).update(action="edited")
    with pytest.raises(AppendOnlyError):
        event.delete()

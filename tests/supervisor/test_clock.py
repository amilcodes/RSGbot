"""Milestone clock: exit gates, stage epochs, sub-routes, the five deadline kinds, bounded adjustments."""

import pytest

from rsg.core.events import DeadlineExpired, FallbackTriggered, NotConfiguredEncountered, PhaseChanged
from rsg.core.knowledge import FactBase, FallbackKind, PhaseId
from rsg.core.ledger import CoordKind
from rsg.core.observation import HudState
from rsg.core.provenance import Provenance
from rsg.core.units import Dimension, Vec3
from rsg.supervisor import DeadlineAdjustmentRejected, DeadlineState, ExitGateChecker
from rsg.supervisor.clock import TICKS_PER_MINUTE
from rsg.supervisor.events import DeadlineAdjusted, DeadlineSatisfied, ExitGateStatusChanged, RouteChanged
from rsg.supervisor.testing import coord, inventory, make_directive, make_supervisor, sup_view

from .test_predicates import KIT

M = TICKS_PER_MINUTE
PICK = inventory({"minecraft:stone_pickaxe": 1})  # past the early-game hold (ClockConfig.early_game_deadlines)


class Sink:
    def __init__(self):
        self.calls = []

    def set_phase(self, phase, stage_epoch, *, key):
        self.calls.append((phase, stage_epoch, key))


def of(sink, cls):
    return [e for e in sink.events if isinstance(e, cls)]


def test_phase_advances_only_through_the_exit_gate():
    phase_sink = Sink()
    sup, _bus, sink = make_supervisor(phase_sink=phase_sink)
    sup.tick(sup_view(0, inventory_snapshot=inventory({"minecraft:dirt": 1})))
    assert sup.phase is PhaseId.OVERWORLD_KIT and sup.stage_epoch == 0
    assert phase_sink.calls[0][:2] == ("overworld_kit", 0)
    st = of(sink, ExitGateStatusChanged)[-1]
    assert st.satisfied is False and any("bucket" in m for m in st.missing)
    sup.tick(sup_view(40, inventory_snapshot=inventory(KIT)))
    assert sup.phase is PhaseId.PORTAL and sup.stage_epoch == 1
    ev = of(sink, PhaseChanged)
    assert [(e.old, e.new, e.stage_epoch) for e in ev] == [("overworld_kit", "portal", 1)]
    assert phase_sink.calls[-1][:2] == ("portal", 1)
    assert phase_sink.calls[-1][2] is sup.milestones._writer  # the ledger's own writer key


def test_unknown_inventory_never_passes_a_gate():
    sup, _bus, _sink = make_supervisor()
    sup.tick(sup_view(0))
    sup.tick(sup_view(40))
    assert sup.phase is PhaseId.OVERWORLD_KIT


def test_condition_gate_needs_every_condition_true():
    sup, _bus, sink = make_supervisor(start_phase=PhaseId.PORTAL)
    portal = coord(CoordKind.OW_PORTAL, Dimension.OVERWORLD, Vec3(0, 64, 0))
    bed = coord(CoordKind.BED_SPAWN, Dimension.OVERWORLD, Vec3(2, 64, 0), attrs={"confirmed_by_message": True}, provenance=Provenance.PIXEL_OVERLAY)
    chest = coord(CoordKind.SPARE_KIT_CHEST, Dimension.OVERWORLD, Vec3(3, 64, 1))
    sup.tick(sup_view(0, coords=[portal, bed]))
    assert sup.phase is PhaseId.PORTAL
    sup.tick(sup_view(40, coords=[portal, bed, chest]))
    assert sup.phase is PhaseId.NETHER_SEARCH and sup.stage_epoch == 1


def test_an_invariant_can_block_the_exit():
    sup, _bus, _sink = make_supervisor()
    sup.clock.block_exit("operator", "hold here")
    sup.tick(sup_view(0, inventory_snapshot=inventory(KIT)))
    assert sup.phase is PhaseId.OVERWORLD_KIT
    sup.clock.unblock_exit("operator")
    sup.tick(sup_view(40, inventory_snapshot=inventory(KIT)))
    assert sup.phase is PhaseId.PORTAL


def test_several_gates_in_one_tick_advance_in_order():
    sup, _bus, sink = make_supervisor(start_phase=PhaseId.PEARLS)
    inv = inventory({"minecraft:ender_pearl": 14, "minecraft:blaze_rod": 7})
    sup.tick(sup_view(0, inventory_snapshot=inv, reached=["fortress.objectives_banked"]))
    assert [e.new for e in of(sink, PhaseChanged)] == ["fortress", "exit_locate"]
    assert sup.stage_epoch == 2


def test_dragon_gate_completes_the_run():
    from rsg.core.observation import ScreenState, ScreenType

    sup, _bus, _sink = make_supervisor(start_phase=PhaseId.DRAGON)
    sup.tick(sup_view(0, screen=ScreenState(screen=ScreenType.CREDITS)))
    assert sup.completed and sup.terminal is not None and sup.terminal.value == "completed"


def test_missing_knowledge_fails_closed():
    facts = FactBase.load_core()  # no recipe facts: the goal graph is NOT_CONFIGURED
    sup, _bus, sink = make_supervisor(facts=facts, exit_gates=None)
    sup.tick(sup_view(0, inventory_snapshot=inventory(KIT)))
    assert sup.phase is PhaseId.OVERWORLD_KIT
    assert of(sink, NotConfiguredEncountered)
    assert sup.ctx.exit_gates.available is False


# --- deadlines ---------------------------------------------------------------------------------------------------


def test_igt_deadline_fires_once_at_minute_8():
    sup, _bus, sink = make_supervisor()
    no_iron = inventory({"minecraft:oak_log": 3, "minecraft:stone_pickaxe": 1})  # past the early-game hold
    sup.tick(sup_view(8 * M - 20, inventory_snapshot=no_iron))
    assert not of(sink, DeadlineExpired)
    r = sup.tick(sup_view(8 * M, inventory_snapshot=no_iron))
    exp = [e for e in of(sink, DeadlineExpired) if e.deadline_id == "ow.iron_deadline"]
    assert len(exp) == 1 and exp[0].threshold == 8.0 and exp[0].fallback_id == "ow.staircase_y40_50"
    assert any(f.fallback_id == "ow.staircase_y40_50" and f.deadline_id == "ow.iron_deadline" for f in of(sink, FallbackTriggered))
    assert any(a.skill == "overworld.staircase_down" and a.params == {"target_y_min": 40, "target_y_max": 50} for a in r.actions)
    sup.tick(sup_view(9 * M, inventory_snapshot=no_iron))
    assert len([e for e in of(sink, DeadlineExpired) if e.deadline_id == "ow.iron_deadline"]) == 1


def test_timed_deadline_met_when_condition_false_at_threshold():
    sup, _bus, sink = make_supervisor()
    sup.tick(sup_view(8 * M, inventory_snapshot=inventory({"minecraft:iron_ore": 3})))
    assert [e.deadline_id for e in of(sink, DeadlineSatisfied)] == ["ow.iron_deadline"]
    assert sup.clock.deadline_states()["ow.iron_deadline"] is DeadlineState.SATISFIED
    sup.tick(sup_view(8 * M + 40, inventory_snapshot=inventory({"minecraft:dirt": 1})))
    assert not [e for e in of(sink, DeadlineExpired) if e.deadline_id == "ow.iron_deadline"]


def test_kit_deadline_forces_a_replan_at_minute_12():
    calls = []
    sup, _bus, sink = make_supervisor(request_replan=lambda trig, note: calls.append((trig, note)))
    r = sup.tick(sup_view(12 * M, inventory_snapshot=inventory({"minecraft:iron_ingot": 8})))
    assert any(e.deadline_id == "ow.kit_deadline" for e in of(sink, DeadlineExpired))
    assert any("core.forced_replan" in x for x in r.replans)
    assert calls and calls[-1][0].value == "deadline_expired"


def test_phase_minutes_deadline_switches_the_route():
    sup, _bus, sink = make_supervisor(phase_routes={"overworld_kit": ["overworld.structure_start", "overworld.structureless"]})
    kit = inventory({"minecraft:dirt": 1, "minecraft:stone_pickaxe": 1})  # past the early-game hold
    sup.tick(sup_view(0, inventory_snapshot=kit))
    assert sup.clock.active_routes() == ("overworld.structure_start",)
    sup.tick(sup_view(2 * M, inventory_snapshot=kit))
    assert sup.clock.active_routes() == ("overworld.structureless",)
    changes = of(sink, RouteChanged)
    assert changes[-1].old == "overworld.structure_start" and changes[-1].source == "fallback"
    assert "overworld.structure_start" in sup.clock.abandoned()


def test_structure_choice_prevents_the_structure_box():
    sup, _bus, sink = make_supervisor()
    sup.tick(sup_view(0))
    sup.ctx.structure_choice = "village"
    sup.tick(sup_view(2 * M))
    assert not [e for e in of(sink, DeadlineExpired) if e.deadline_id == "ow.structure_box"]
    assert sup.clock.deadline_states()["ow.structure_box"] is DeadlineState.SATISFIED


def test_route_minutes_follow_the_active_route():
    sup, _bus, sink = make_supervisor(start_phase=PhaseId.PEARLS)
    inv = inventory({"minecraft:ender_pearl": 2})
    sup.tick(sup_view(0, inventory_snapshot=inv))
    assert sup.clock.active_routes() == ("pearls.barter",)
    sup.tick(sup_view(12 * M - 20, inventory_snapshot=inv))
    assert not of(sink, DeadlineExpired)
    sup.tick(sup_view(12 * M, inventory_snapshot=inv))
    assert [e.deadline_id for e in of(sink, DeadlineExpired)] == ["pearls.barter_budget"]
    assert sup.clock.active_routes() == ("pearls.warped_forest_endermen",)
    # the endermen budget counts from the switch, not from the phase start
    sup.tick(sup_view(12 * M + 19 * M, inventory_snapshot=inv))
    assert len(of(sink, DeadlineExpired)) == 1
    sup.tick(sup_view(12 * M + 20 * M, inventory_snapshot=inv))
    assert [e.deadline_id for e in of(sink, DeadlineExpired)][-1] == "pearls.endermen_budget"
    assert sup.clock.active_routes() == ("pearls.overworld_endermen",)


def test_directive_cannot_revive_an_abandoned_route():
    sup, _bus, _sink = make_supervisor(start_phase=PhaseId.PEARLS)
    sup.tick(sup_view(0))
    sup.tick(sup_view(12 * M))
    from rsg.core.directive import ObjectiveSpec

    v = sup.directives.submit(make_directive(sup, objectives=(ObjectiveSpec(kind="route", target="pearls.barter"),)))
    assert v.accepted and ("objectives", "pearls.barter", "abandoned_route") in v.dropped_parts
    assert sup.clock.active_routes() == ("pearls.warped_forest_endermen",)


def test_dusk_deadline_on_day_time_and_rearms_next_day():
    sup, _bus, sink = make_supervisor()
    surface = dict(dimension=Dimension.OVERWORLD, inventory_snapshot=PICK)
    sup.tick(sup_view(100, day_time=12_522, **surface))
    assert not of(sink, DeadlineExpired)
    r = sup.tick(sup_view(140, day_time=12_523, **surface))
    assert [e.deadline_id for e in of(sink, DeadlineExpired)] == ["ow.dusk"]
    assert any(a.skill == "survival.sleep_or_seal_in" for a in r.actions)
    sup.tick(sup_view(200, day_time=13_000, **surface))
    assert len(of(sink, DeadlineExpired)) == 1
    sup.tick(sup_view(300, day_time=100, **surface))  # a new day
    assert sup.clock.deadline_states()["ow.dusk"] is DeadlineState.ARMED
    sup.tick(sup_view(400, day_time=12_600, **surface))
    assert [e.deadline_id for e in of(sink, DeadlineExpired)].count("ow.dusk") == 2


def test_dusk_is_watched_all_night():
    sup, _bus, sink = make_supervisor()
    sealed = {"survival.enclosure": {"walled_in": True, "roofed": True, "wall_thickness_blocks": 2}}
    sup.tick(sup_view(100, day_time=12_600, dimension=Dimension.OVERWORLD, extras=sealed, inventory_snapshot=PICK))
    assert not of(sink, DeadlineExpired)
    sup.tick(sup_view(140, day_time=14_000, dimension=Dimension.OVERWORLD, inventory_snapshot=PICK))
    assert [e.deadline_id for e in of(sink, DeadlineExpired)] == ["ow.dusk"]


def test_condition_deadline_edges_rearm_and_refire_interval():
    sup, _bus, sink = make_supervisor(start_phase=PhaseId.FORTRESS)
    low = HudState(health=8, hunger=20)
    ok = HudState(health=20, hunger=20)
    inv = inventory({"minecraft:blaze_rod": 1})
    fired = lambda: [e for e in of(sink, DeadlineExpired) if e.deadline_id == "fortress.low_health"]  # noqa: E731
    sup.tick(sup_view(0, hud=low, inventory_snapshot=inv))
    assert len(fired()) == 1
    sup.tick(sup_view(20, hud=low, inventory_snapshot=inv))
    assert len(fired()) == 1  # still low: no repeat
    sup.tick(sup_view(40, hud=ok, inventory_snapshot=inv))
    sup.tick(sup_view(200, hud=ok, inventory_snapshot=inv))  # false for 8 s: re-armed
    assert sup.clock.deadline_states()["fortress.low_health"] is DeadlineState.ARMED
    sup.tick(sup_view(220, hud=low, inventory_snapshot=inv))
    assert len(fired()) == 1  # inside the 30 s minimum refire interval
    sup.tick(sup_view(620, hud=low, inventory_snapshot=inv))
    assert len(fired()) == 2


def test_condition_deadline_on_unknown_reading_does_not_fire():
    sup, _bus, sink = make_supervisor(start_phase=PhaseId.FORTRESS)
    sup.tick(sup_view(0))
    assert not of(sink, DeadlineExpired)


# --- adjustments ----------------------------------------------------------------------------------------------------


def test_adjustments_only_inside_bounds():
    sup, _bus, sink = make_supervisor()
    assert sup.clock.adjust("ow.iron_deadline", 9.0, source="d-1") == 9.0
    assert of(sink, DeadlineAdjusted)[-1].new == 9.0
    with pytest.raises(DeadlineAdjustmentRejected) as e:
        sup.clock.adjust("ow.iron_deadline", 9.5, source="d-2")
    assert e.value.reason == "out_of_bounds"
    with pytest.raises(DeadlineAdjustmentRejected) as e:
        sup.clock.adjust("fortress.low_health", 5.0, source="d-3")
    assert e.value.reason == "fixed"
    with pytest.raises(DeadlineAdjustmentRejected) as e:
        sup.clock.adjust("ow.no_such", 5.0, source="d-4")
    assert e.value.reason == "unknown"
    with pytest.raises(DeadlineAdjustmentRejected):
        sup.clock.adjust("ow.dusk", 12_600, source="d-5")  # dusk may only come earlier
    assert sup.clock.threshold("ow.iron_deadline") == 9.0


def test_adjusted_threshold_moves_the_timer():
    sup, _bus, sink = make_supervisor()
    sup.clock.adjust("ow.iron_deadline", 6.0, source="test")
    sup.tick(sup_view(6 * M, inventory_snapshot=inventory({"minecraft:dirt": 1, "minecraft:stone_pickaxe": 1})))
    exp = [e for e in of(sink, DeadlineExpired) if e.deadline_id == "ow.iron_deadline"]
    assert exp and exp[0].threshold == 6.0


def test_deadlines_cannot_be_deleted():
    sup, _bus, _sink = make_supervisor()
    clock = sup.clock
    assert not any(hasattr(clock, n) for n in ("delete", "remove_deadline", "disable", "cancel_deadline"))
    timed = {d.id for p in sup.table.phases for d in p.deadlines if d.threshold is not None}
    sup.clock.adjust("ow.kit_deadline", 14.0, source="t")
    assert set(clock.thresholds()) == timed


def test_strategist_state_and_remaining_time():
    sup, _bus, _sink = make_supervisor()
    v = sup_view(3 * M, day_time=5000, inventory_snapshot=inventory({"minecraft:dirt": 1}))
    sup.tick(v)
    st = sup.strategist_state(v)
    assert st["phase"] == "overworld_kit" and st["stage_epoch"] == 0
    assert st["next_milestone"] == "ow.logs"
    assert st["deadlines"]["ow.iron_deadline"] == 8.0
    rem = st["deadline_remaining"]
    assert rem["ow.iron_deadline"] == pytest.approx(5.0)
    assert rem["ow.dusk"] == pytest.approx(12_523 - 5000)


def test_fallback_kinds_in_the_table_are_all_handled():
    sup, _bus, _sink = make_supervisor()
    kinds = {f.kind for f in sup.table.fallbacks}
    assert kinds <= {FallbackKind.SKILL, FallbackKind.ROUTE_SWITCH, FallbackKind.REPLAN, FallbackKind.PHASE_RESTART}


def test_exit_gate_checker_reports_goal_graph():
    from rsg.supervisor.testing import default_facts

    eg = ExitGateChecker(default_facts())
    assert eg.available
    items = eg.relevant_items(sup_phase := make_supervisor()[0].table.phase("overworld_kit"))
    assert "minecraft:birch_log" in items and "minecraft:iron_ore" in items
    assert sup_phase.id is PhaseId.OVERWORLD_KIT


# --- review fixes: dusk re-fire, route budgets, fault isolation ------------------------------------------------------


def test_dusk_refires_the_same_night_after_leaving_the_shelter():
    sup, _bus, sink = make_supervisor()
    surface = dict(dimension=Dimension.OVERWORLD, inventory_snapshot=PICK)
    sealed = {"survival.enclosure": {"walled_in": True, "roofed": True, "wall_thickness_blocks": 2}}
    r = sup.tick(sup_view(100, day_time=12_523, **surface))
    assert [e.deadline_id for e in of(sink, DeadlineExpired)] == ["ow.dusk"]
    assert any(a.skill == "survival.sleep_or_seal_in" for a in r.actions)
    sup.actions.clear()  # the fallback ran
    # sealed in long enough to re-arm (condition_rearm_s), still the same night
    for k in range(1, 9):
        sup.tick(sup_view(100 + 20 * k, day_time=12_523 + 20 * k, extras=sealed, **surface))
    assert sup.clock.deadline_states()["ow.dusk"] is DeadlineState.ARMED
    # exposed again at 15 000: the hard gate fires a second time and queues the fallback again
    r = sup.tick(sup_view(2_600, day_time=15_000, **surface))
    assert [e.deadline_id for e in of(sink, DeadlineExpired)].count("ow.dusk") == 2
    assert any(a.skill == "survival.sleep_or_seal_in" for a in sup.actions.pending())


def test_dusk_does_not_refire_while_still_exposed_inside_the_refire_interval():
    sup, _bus, sink = make_supervisor()
    surface = dict(dimension=Dimension.OVERWORLD, inventory_snapshot=PICK)
    sup.tick(sup_view(100, day_time=12_523, **surface))
    sup.tick(sup_view(140, day_time=12_563, **surface))
    sup.tick(sup_view(1_000, day_time=13_423, **surface))  # never re-armed: still exposed
    assert [e.deadline_id for e in of(sink, DeadlineExpired)].count("ow.dusk") == 1


def test_stables_switch_keeps_the_barter_budget_running():
    from rsg.core.ledger import CoordKind as CK

    sup, _bus, sink = make_supervisor(start_phase=PhaseId.PEARLS)
    inv = inventory({"minecraft:ender_pearl": 2})
    sup.tick(sup_view(0, inventory_snapshot=inv))
    stables = coord(CK.BASTION, Dimension.NETHER, Vec3(100, 70, 0), attrs={"bastion_type": "stables"})
    sup.tick(sup_view(5 * M, inventory_snapshot=inv, coords=[stables]))
    assert [e.deadline_id for e in of(sink, DeadlineExpired)] == ["pearls.stables"]
    route = sup.clock.active_route()
    assert route.route_id == "pearls.next_source" and route.budget_route == "pearls.barter"
    assert "pearls.barter_budget" in sup.clock.remaining(sup_view(5 * M))
    sup.tick(sup_view(12 * M - 20, inventory_snapshot=inv))
    assert "pearls.barter_budget" not in [e.deadline_id for e in of(sink, DeadlineExpired)]
    sup.tick(sup_view(12 * M, inventory_snapshot=inv))
    assert [e.deadline_id for e in of(sink, DeadlineExpired)][-1] == "pearls.barter_budget"
    assert sup.clock.active_routes() == ("pearls.warped_forest_endermen",)


def test_directive_ping_pong_cannot_reset_a_route_budget():
    from rsg.core.directive import ObjectiveSpec

    sup, _bus, sink = make_supervisor(start_phase=PhaseId.PEARLS)
    sup.tick(sup_view(0, inventory_snapshot=inventory({"minecraft:ender_pearl": 1})))
    targets = ["pearls.warped_forest_endermen", "pearls.barter"]
    t = 0
    for k in range(6):  # alternate every 4 minutes: 3 spans on each route
        t += 4 * M
        for j in range(1, 5):  # a new coordinate entry a minute: ledger progress keeps the anti-stall quiet
            n = 4 * k + j
            seen = [coord(CoordKind.FORTRESS, Dimension.NETHER, Vec3(i, 70, 0), entry_id=f"fortress-{i}") for i in range(n)]
            sup.tick(sup_view(t - 4 * M + j * M, inventory_snapshot=inventory({"minecraft:ender_pearl": 2}), coords=seen))
        if of(sink, DeadlineExpired):
            break
        v = sup.directives.submit(make_directive(sup, objectives=(ObjectiveSpec(kind="route", target=targets[k % 2]),)))
        assert v.accepted
    fired = [e.deadline_id for e in of(sink, DeadlineExpired)]
    # barter ran 0-4, 8-12 and reached 12 minutes in total at t=20 (warped forest was 4-8, 12-16, 16-20)
    assert fired and fired[0] == "pearls.barter_budget"
    assert t <= 24 * M


def test_exit_gate_fault_never_disables_the_dusk_deadline():
    from rsg.core.events import EventBus

    class Broken(ExitGateChecker):
        def check(self, *a, **kw):
            raise RuntimeError("goal graph exploded")

    from rsg.supervisor.testing import default_facts

    facts = default_facts()
    sup, bus, sink = make_supervisor(exit_gates=Broken(facts))
    r = sup.tick(sup_view(100, day_time=12_600, dimension=Dimension.OVERWORLD, inventory_snapshot=inventory({"minecraft:dirt": 1, "minecraft:stone_pickaxe": 1})))
    assert [e.deadline_id for e in of(sink, DeadlineExpired)] == ["ow.dusk"]
    assert any(a.skill == "survival.sleep_or_seal_in" for a in r.actions)
    from rsg.supervisor.events import ExecutiveError

    assert any(e.step.startswith("clock.exit") for e in of(sink, ExecutiveError))
    assert sup.phase is PhaseId.OVERWORLD_KIT


def test_raising_deadline_condition_takes_its_unknown_branch():
    sup, _bus, sink = make_supervisor()

    def boom(view, args):
        raise RuntimeError("payload malformed")

    from rsg.core.predicates import OnUnknown

    sup.predicates.register("supervisor.exposed_on_surface", boom, "broken", OnUnknown.TRUE, replace=True)
    sup.tick(sup_view(100, day_time=12_600, inventory_snapshot=PICK))
    assert [e.deadline_id for e in of(sink, DeadlineExpired)] == ["ow.dusk"]

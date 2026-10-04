"""Each invariant violation triggers its on_violation action (INV-A..INV-G)."""

from rsg.core.bodylock import Priority
from rsg.core.catalogs import load_invariants
from rsg.core.events import InvariantViolated, ReplanForced
from rsg.core.knowledge import PhaseId
from rsg.core.ledger import CoordKind
from rsg.core.observation import HudState
from rsg.core.provenance import Provenance
from rsg.core.strategist import TOP_LEVEL_GOAL, ContextSection, StrategistRequest, StrategistTrigger
from rsg.core.units import Dimension, Vec3
from rsg.supervisor import INVARIANT_ACTIONS, INVARIANT_CHECKS, ActionSource
from rsg.supervisor.testing import coord, inventory, make_supervisor, sup_view


def of(sink, cls):
    return [e for e in sink.events if isinstance(e, cls)]


def actions(sup, inv):
    return [a for a in sup.actions.pending() if a.source is ActionSource.INVARIANT and a.source_id == inv]


def bed(eid="bed_spawn-1", pos=Vec3(0, 64, 0)):
    return coord(CoordKind.BED_SPAWN, Dimension.OVERWORLD, pos, entry_id=eid, attrs={"confirmed_by_message": True}, provenance=Provenance.PIXEL_OVERLAY)


def test_table_matches_core_data():
    specs = load_invariants()
    assert {s.id for s in specs} == set(INVARIANT_ACTIONS)
    assert {s.check for s in specs} == set(INVARIANT_CHECKS)
    for s in specs:
        for skill in INVARIANT_ACTIONS[s.id].skills:
            assert skill in s.on_violation, (s.id, skill)


def test_inv_a_unprotected_container_forces_banking():
    sup, _bus, sink = make_supervisor()
    chest = coord(CoordKind.BANK_CHEST, Dimension.OVERWORLD, Vec3(2, 64, 0), attrs={"contents": {"ender_pearl": 12, "blaze_rod": 7}})
    sup.tick(sup_view(0, coords=[bed(), chest]))
    assert [a.skill for a in actions(sup, "INV-A")] == ["survival.bank_or_retrieve"]
    assert of(sink, InvariantViolated)[0].invariant_id == "INV-A"
    sealed = coord(
        CoordKind.BANK_CHEST,
        Dimension.OVERWORLD,
        Vec3(2, 64, 0),
        attrs={"contents": {"ender_pearl": 12}, "sealed": True, "respawn_entry_id": "bed_spawn-1"},
    )
    sup.tick(sup_view(40, coords=[bed(), sealed]))
    assert actions(sup, "INV-A") == []  # resolved


def test_inv_a_chest_beside_an_old_respawn_point_is_a_violation():
    sup, _bus, _sink = make_supervisor()
    chest = coord(
        CoordKind.BANK_CHEST, Dimension.OVERWORLD, Vec3(2, 64, 0), attrs={"contents": {"ender_pearl": 3}, "sealed": True, "respawn_entry_id": "bed_spawn-OLD"}
    )
    r = sup.tick(sup_view(0, coords=[bed(), chest]))
    v = next(x for x in r.invariants if x.spec.id == "INV-A")
    assert v.result.holds is False and "not beside the active respawn point" in v.result.detail


def test_inv_a_destroyed_chest_until_items_are_carried_again():
    sup, _bus, _sink = make_supervisor()
    boom = coord(CoordKind.BANK_CHEST, Dimension.OVERWORLD, Vec3(2, 64, 0), attrs={"contents": {"ender_pearl": 12, "blaze_rod": 7}, "destroyed": True})
    sup.tick(sup_view(0, coords=[bed(), boom], inventory_snapshot=inventory({"minecraft:dirt": 1})))
    assert [a.skill for a in actions(sup, "INV-A")] == ["survival.bank_or_retrieve"]
    sup.tick(sup_view(40, coords=[bed(), boom], inventory_snapshot=inventory({"minecraft:ender_pearl": 12, "minecraft:blaze_rod": 7})))
    assert actions(sup, "INV-A") == []


def test_inv_b_preempts_to_fill_frames():
    sup, _bus, _sink = make_supervisor(start_phase=PhaseId.STRONGHOLD)
    frames = {"endgame.portal_frames": {"visible": True, "filled": 2, "total": 12}}
    r = sup.tick(sup_view(0, extras=frames, inventory_snapshot=inventory({"minecraft:ender_eye": 10})))
    acts = actions(sup, "INV-B")
    assert [a.skill for a in acts] == ["endgame.fill_frames_but_one"] and acts[0].preempt
    assert r.cancel_running == "supervisor.preempted"
    done = {"endgame.portal_frames": {"visible": True, "filled": 11, "total": 12}}
    sup.tick(sup_view(40, extras=done, inventory_snapshot=inventory({"minecraft:ender_eye": 1})))
    assert actions(sup, "INV-B") == []


def test_inv_c_banks_before_the_fortress_leg_exclusively():
    sup, _bus, _sink = make_supervisor(start_phase=PhaseId.FORTRESS)
    sup.tick(sup_view(0, inventory_snapshot=inventory({"minecraft:ender_pearl": 14, ("minecraft:potion", "fire_resistance"): 1})))
    acts = actions(sup, "INV-C")
    assert [a.skill for a in acts] == ["survival.bank_objectives"] and acts[0].exclusive
    # one fire-resistance potion may be kept; two are a violation
    sup2, _b, _s = make_supervisor(start_phase=PhaseId.FORTRESS)
    r = sup2.tick(sup_view(0, inventory_snapshot=inventory({("minecraft:potion", "fire_resistance"): 2})))
    assert next(v for v in r.invariants if v.spec.id == "INV-C").result.holds is False
    sup.tick(sup_view(40, inventory_snapshot=inventory({("minecraft:potion", "fire_resistance"): 1})))
    assert actions(sup, "INV-C") == []


def test_inv_d_blocks_exit_and_forces_respawn_then_kit():
    sup, _bus, _sink = make_supervisor(start_phase=PhaseId.PORTAL)
    portal = coord(CoordKind.OW_PORTAL, Dimension.OVERWORLD, Vec3(0, 64, 0))
    sup.tick(sup_view(0, coords=[portal]))
    assert [a.skill for a in actions(sup, "INV-D")] == ["survival.set_respawn"]
    assert "INV-D" in sup.clock.evaluate_exit(sup_view(0, coords=[portal])).blocked_by
    sup.tick(sup_view(40, coords=[portal, bed(pos=Vec3(2, 64, 0))]))
    assert [a.skill for a in actions(sup, "INV-D")] == ["survival.place_spare_kit"]
    chest = coord(CoordKind.SPARE_KIT_CHEST, Dimension.OVERWORLD, Vec3(1, 64, 2))
    sup.tick(sup_view(80, coords=[portal, bed(pos=Vec3(2, 64, 0)), chest]))
    assert actions(sup, "INV-D") == []
    assert sup.phase is PhaseId.NETHER_SEARCH  # unblocked and the gate held


def test_inv_d_holds_before_the_base_exists():
    sup, _bus, _sink = make_supervisor(start_phase=PhaseId.PORTAL)
    r = sup.tick(sup_view(0))
    assert next(v for v in r.invariants if v.spec.id == "INV-D").result.holds is True


def test_inv_e_eat_and_reflex_when_health_drops():
    sup, _bus, _sink = make_supervisor()
    food = inventory({"minecraft:cooked_beef": 5})
    sup.tick(sup_view(0, hud=HudState(health=18, hunger=15), inventory_snapshot=food))
    a = actions(sup, "INV-E")
    assert [x.skill for x in a] == ["survival.eat"] and a[0].priority is Priority.SUPERVISOR and not a[0].preempt
    sup.tick(sup_view(20, hud=HudState(health=16, hunger=15), inventory_snapshot=food))
    r = sup.tick(sup_view(40, hud=HudState(health=14, hunger=15), inventory_snapshot=food))
    a = actions(sup, "INV-E")
    assert a[0].priority is Priority.REFLEX and a[0].preempt
    assert r.cancel_running == "supervisor.preempted"


def test_inv_e_full_health_or_full_hunger_holds():
    sup, _bus, _sink = make_supervisor()
    r = sup.tick(sup_view(0, hud=HudState(health=20, hunger=10), inventory_snapshot=inventory({"minecraft:bread": 3})))
    assert next(v for v in r.invariants if v.spec.id == "INV-E").result.holds is True
    r = sup.tick(sup_view(40, hud=HudState(health=10, hunger=18), inventory_snapshot=inventory({"minecraft:bread": 3})))
    assert next(v for v in r.invariants if v.spec.id == "INV-E").result.holds is True


def test_inv_e_without_safe_food_logs_but_forces_nothing():
    sup, _bus, sink = make_supervisor()
    r = sup.tick(sup_view(0, hud=HudState(health=12, hunger=10), inventory_snapshot=inventory({"minecraft:rotten_flesh": 4})))
    v = next(v for v in r.invariants if v.spec.id == "INV-E")
    assert v.result.holds is False and v.result.required_action is None
    assert actions(sup, "INV-E") == []
    assert of(sink, InvariantViolated)[-1].severity == "warning"


def test_inv_f_shelter_geometry():
    sup, _bus, _sink = make_supervisor()
    thin = {"survival.enclosure": {"walled_in": True, "roofed": True, "wall_thickness_blocks": 1, "interior_width_blocks": 1}}
    sup.tick(sup_view(0, extras=thin))
    assert [a.skill for a in actions(sup, "INV-F")] == ["survival.reinforce_shelter"]
    wide = {"survival.enclosure": {"walled_in": True, "roofed": True, "wall_thickness_blocks": 1, "interior_width_blocks": 3}}
    sup.tick(sup_view(40, extras=wide))
    assert actions(sup, "INV-F") == []
    unknown = {"survival.enclosure": {"walled_in": True, "roofed": True}}
    r = sup.tick(sup_view(80, extras=unknown))
    assert next(v for v in r.invariants if v.spec.id == "INV-F").result.holds is None


def _request(sup, *, milestone=None, goal=True):
    nm = milestone or sup.next_milestone()
    goal_text = (TOP_LEVEL_GOAL + " " if goal else "") + f"Next milestone: {nm}"
    return StrategistRequest(
        trigger=StrategistTrigger.PERIODIC,
        stage_epoch=sup.stage_epoch,
        view_seq=1,
        next_milestone=nm,
        sections={
            ContextSection.PROTOCOL: "protocol",
            ContextSection.GOAL: goal_text if goal else f"{TOP_LEVEL_GOAL} Next milestone: {nm}",
            ContextSection.STATE_DIGEST: "{}",
            ContextSection.OPTIONS: "none",
        },
    )


def test_inv_g_goal_restatement_forces_a_replan():
    calls = []
    sup, _bus, sink = make_supervisor(request_replan=lambda t, n: calls.append(t))
    assert sup.check_strategist_request(_request(sup)) is True
    sup.tick(sup_view(0))
    assert not of(sink, ReplanForced)
    assert sup.check_strategist_request(_request(sup, milestone="pearls.pearls_14")) is False
    r = sup.tick(sup_view(40))
    assert any(x.startswith("INV-G") for x in r.replans)
    assert StrategistTrigger.INVARIANT_VIOLATED in calls


def test_violation_events_on_edges_and_repeats_only():
    sup, _bus, sink = make_supervisor()
    thin = {"survival.enclosure": {"walled_in": True, "roofed": True, "wall_thickness_blocks": 1}}
    for t in range(0, 200, 20):  # 10 s of 1 Hz ticks: edge + no repeat before 10 s
        sup.tick(sup_view(t, extras=thin))
    assert len([e for e in of(sink, InvariantViolated) if e.invariant_id == "INV-F"]) == 1
    sup.tick(sup_view(200, extras=thin))
    assert len([e for e in of(sink, InvariantViolated) if e.invariant_id == "INV-F"]) == 2


# --- review fixes ------------------------------------------------------------------------------------------------------


def inv_result(r, inv):
    return next(v for v in r.invariants if v.spec.id == inv).result


def test_inv_a_unread_unsealed_chest_is_unknown_not_safe():
    sup, _bus, _sink = make_supervisor()
    chest = coord(CoordKind.BANK_CHEST, Dimension.OVERWORLD, Vec3(2, 64, 0))  # no contents label
    r = sup.tick(sup_view(0, coords=[bed(), chest]))
    res = inv_result(r, "INV-A")
    assert res.holds is None and "never read" in res.detail
    assert sup.predicates.evaluate(__import__("rsg.core.predicates", fromlist=["PredicateSpec"]).PredicateSpec(name="supervisor.inv_irreplaceables_protected"), sup_view(0, coords=[bed(), chest])).value is None


def test_inv_a_unread_chest_after_pearls_left_the_inventory_is_violated():
    from rsg.core.stamp import Stamp

    sup, _bus, _sink = make_supervisor()
    sup.tick(sup_view(0, coords=[bed()], inventory_snapshot=inventory({"minecraft:ender_pearl": 12})))
    chest = coord(CoordKind.BANK_CHEST, Dimension.OVERWORLD, Vec3(2, 64, 0)).model_copy(update={"stamp": Stamp(tick=10, wall=0.5)})
    r = sup.tick(sup_view(40, coords=[bed(), chest], inventory_snapshot=inventory({"minecraft:dirt": 1})))
    res = inv_result(r, "INV-A")
    assert res.holds is False and "12x ender_pearl" in res.detail
    assert [a.skill for a in actions(sup, "INV-A")] == ["survival.bank_or_retrieve"]


def test_inv_a_unread_chest_sealed_beside_the_respawn_point_is_protected():
    sup, _bus, _sink = make_supervisor()
    chest = coord(CoordKind.BANK_CHEST, Dimension.OVERWORLD, Vec3(2, 64, 0), attrs={"sealed": True, "respawn_entry_id": "bed_spawn-1"})
    r = sup.tick(sup_view(0, coords=[bed(), chest]))
    assert inv_result(r, "INV-A").holds is True


def test_inv_d_active_once_the_portal_is_lit_and_exclusive():
    sup, _bus, _sink = make_supervisor(start_phase=PhaseId.PORTAL)
    r = sup.tick(sup_view(0, dimension=Dimension.OVERWORLD, reached=["portal.lit"]))
    assert inv_result(r, "INV-D").holds is False
    acts = actions(sup, "INV-D")
    assert [a.skill for a in acts] == ["survival.set_respawn"] and acts[0].exclusive
    assert "INV-D" in sup.clock.evaluate_exit(sup_view(0, reached=["portal.lit"])).blocked_by


def test_inv_d_proposed_portal_entry_starts_the_base():
    from rsg.core.ledger import EntryStatus

    sup, _bus, _sink = make_supervisor(start_phase=PhaseId.PORTAL)
    portal = coord(CoordKind.OW_PORTAL, Dimension.OVERWORLD, Vec3(0, 64, 0)).model_copy(update={"status": EntryStatus.PROPOSED})
    sup.tick(sup_view(0, coords=[portal], dimension=Dimension.OVERWORLD))
    assert [a.skill for a in actions(sup, "INV-D")] == ["survival.set_respawn"]


def test_inv_d_in_the_nether_forces_no_bed_skill_and_replans():
    sup, _bus, sink = make_supervisor(start_phase=PhaseId.PORTAL)
    portal = coord(CoordKind.OW_PORTAL, Dimension.OVERWORLD, Vec3(0, 64, 0))
    r = sup.tick(sup_view(0, coords=[portal], dimension=Dimension.NETHER))
    res = inv_result(r, "INV-D")
    assert res.holds is False and res.required_action is None and "return to the base" in res.detail
    assert actions(sup, "INV-D") == []
    assert any(e.reason.startswith("INV-D") for e in of(sink, ReplanForced))
    n = len(of(sink, ReplanForced))
    sup.tick(sup_view(40, coords=[portal], dimension=Dimension.NETHER))
    assert len(of(sink, ReplanForced)) == n  # once per episode, not every second


def test_inv_d_bed_and_chest_without_a_recorded_portal_position_is_unknown():
    sup, _bus, _sink = make_supervisor(start_phase=PhaseId.PORTAL)
    chest = coord(CoordKind.SPARE_KIT_CHEST, Dimension.OVERWORLD, Vec3(1, 64, 2))
    r = sup.tick(sup_view(0, coords=[bed(), chest], reached=["portal.lit"], dimension=Dimension.OVERWORLD))
    assert inv_result(r, "INV-D").holds is None
    assert actions(sup, "INV-D") == []


def test_unregistered_preempting_skill_is_never_queued():
    from rsg.core.events import NotConfiguredEncountered

    sup, _bus, sink = make_supervisor(start_phase=PhaseId.STRONGHOLD, skill_names=lambda: {"overworld.travel_to"})
    frames = {"endgame.portal_frames": {"visible": True, "filled": 2, "total": 12}}
    for t in (0, 20, 40):
        r = sup.tick(sup_view(t, extras=frames, inventory_snapshot=inventory({"minecraft:ender_eye": 11})))
        assert r.cancel_running is None
    assert actions(sup, "INV-B") == []
    assert [e.component for e in of(sink, NotConfiguredEncountered)].count("skill:endgame.fill_frames_but_one") == 1


def test_dropped_invariant_action_is_held_off_then_retried():
    sup, _bus, _sink = make_supervisor(start_phase=PhaseId.STRONGHOLD, skill_names=lambda: {"endgame.fill_frames_but_one"})
    frames = {"endgame.portal_frames": {"visible": True, "filled": 2, "total": 12}}
    eyes = inventory({"minecraft:ender_eye": 11})
    r = sup.tick(sup_view(0, extras=frames, inventory_snapshot=eyes))
    assert r.cancel_running == "supervisor.preempted"
    a = actions(sup, "INV-B")[0]
    for _ in range(sup.actions.max_attempts):
        sup.actions.note_attempt(a, "gate_blocked", "gate.test")
    assert actions(sup, "INV-B") == []
    for t in (20, 40, 600):
        r = sup.tick(sup_view(t, extras=frames, inventory_snapshot=eyes))
        assert r.cancel_running is None and actions(sup, "INV-B") == []  # held off: no preemption storm
    cooldown = int(sup.config.stall.loop_cooldown_s * 20)
    r = sup.tick(sup_view(cooldown + 20, extras=frames, inventory_snapshot=eyes))
    assert [x.skill for x in actions(sup, "INV-B")] == ["endgame.fill_frames_but_one"]

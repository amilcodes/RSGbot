"""Anti-stall levels (re-plan, scripted fallback, route change, STALLED) and loop detection."""

from rsg.core.events import FallbackTriggered, LoopDetected, ReplanForced, StallDetected
from rsg.core.knowledge import PhaseId, load_phase_table
from rsg.core.ledger import CoordKind
from rsg.core.outcome import Issuer, Outcome, SkillCall
from rsg.core.records import AttemptOutcome
from rsg.core.units import Dimension, Vec3
from rsg.supervisor import DEFAULT_STALL_FALLBACKS, ActionSource
from rsg.supervisor.events import RouteChanged
from rsg.supervisor.testing import coord, evidence, inventory, make_supervisor, sup_view

SEC = 20


def of(sink, cls):
    return [e for e in sink.events if isinstance(e, cls)]


def test_default_stall_fallbacks_exist_in_their_phase():
    table = load_phase_table()
    for phase, fb in DEFAULT_STALL_FALLBACKS.items():
        spec = table.phase(phase)
        if fb is None:
            continue
        assert fb in {d.fallback for d in spec.deadlines}, (phase, fb)


def test_three_stall_levels_then_stalled():
    calls = []
    sup, _bus, sink = make_supervisor(request_replan=lambda t, n: calls.append((t, n)))
    inv = inventory({"minecraft:dirt": 5})
    window = sup.table.phase("overworld_kit").stall_seconds * SEC
    t = 0
    sup.tick(sup_view(t, inventory_snapshot=inv))
    levels = []
    for _ in range(6):
        t += int(window)
        r = sup.tick(sup_view(t, inventory_snapshot=inv))
        if r.stall:
            levels.append(r.stall.level)
            if r.terminal:
                break
    assert levels[:3] == [1, 2, 3]
    stalls = of(sink, StallDetected)
    assert [s.level for s in stalls][:3] == [1, 2, 3]
    assert stalls[0].seconds_without_progress == window / SEC
    # level 1: re-plan; level 2: the phase's scripted fallback; level 3: core.route_change
    fbs = [f.fallback_id for f in of(sink, FallbackTriggered)]
    assert "ow.go_structureless" in fbs and "core.route_change" in fbs
    assert of(sink, ReplanForced)
    assert sup.terminal is AttemptOutcome.STALLED
    assert levels == [1, 2, 3, 3, 3]  # max_level3_repeats = 2 tolerated, the third ends the run


def test_progress_resets_the_level():
    sup, _bus, sink = make_supervisor()
    window = int(sup.table.phase("overworld_kit").stall_seconds * SEC)
    sup.tick(sup_view(0, inventory_snapshot=inventory({"minecraft:dirt": 5})))
    sup.tick(sup_view(window, inventory_snapshot=inventory({"minecraft:dirt": 5})))
    assert sup.stall.level == 1
    # a goal-relevant item rises: progress
    sup.tick(sup_view(window + 40, inventory_snapshot=inventory({"minecraft:dirt": 5, "minecraft:birch_log": 2})))
    assert sup.stall.level == 0
    # an irrelevant item (potatoes!) rising is not progress
    t = window + 40
    for n in range(1, 4):
        t += window
        sup.tick(sup_view(t, inventory_snapshot=inventory({"minecraft:dirt": 5, "minecraft:birch_log": 2, "minecraft:potato": 10 * n})))
    assert sup.stall.level == 3


def test_new_coordinate_entry_is_progress_but_hazards_are_not():
    sup, _bus, _sink = make_supervisor()
    window = int(sup.table.phase("overworld_kit").stall_seconds * SEC)
    sup.tick(sup_view(0))
    hz = coord(CoordKind.HAZARD, Dimension.OVERWORLD, Vec3(1, 60, 1), entry_id="hazard-1")
    sup.tick(sup_view(window, coords=[hz]))
    assert sup.stall.level == 1
    village = coord(CoordKind.VILLAGE, Dimension.OVERWORLD, Vec3(100, 64, 1), entry_id="village-1")
    sup.tick(sup_view(window + 20, coords=[hz, village]))
    assert sup.stall.level == 0


def test_level_three_abandons_the_route():
    sup, _bus, sink = make_supervisor(start_phase=PhaseId.PEARLS)
    window = int(sup.table.phase("pearls").stall_seconds * SEC)
    inv = inventory({"minecraft:ender_pearl": 2})
    sup.tick(sup_view(0, inventory_snapshot=inv))
    for k in range(1, 4):
        sup.tick(sup_view(k * window, inventory_snapshot=inv))
    # level 2 switched to warped-forest endermen; level 3 abandoned that route for the
    # endermen budget's own fallback target, so the phase never runs without a route
    changes = [(c.old, c.new, c.source) for c in of(sink, RouteChanged)]
    assert ("pearls.barter", "pearls.warped_forest_endermen", "stall") in changes
    assert ("pearls.warped_forest_endermen", "pearls.overworld_endermen", "stall") in changes
    assert sup.clock.active_routes() == ("pearls.overworld_endermen",)
    assert {"pearls.barter", "pearls.warped_forest_endermen"} <= sup.clock.abandoned()


def test_level_three_keeps_a_timed_route_active():
    """Abandoning the barter route at level 3 activates warped-forest endermen, whose budget keeps running."""
    sup, _bus, sink = make_supervisor(start_phase=PhaseId.PEARLS)
    sup.tick(sup_view(0))
    assert sup.clock.active_routes() == ("pearls.barter",)
    sup.clock.abandon_route(tick=100, reason="stall level 3")
    assert sup.clock.active_routes() == ("pearls.warped_forest_endermen",)
    assert sup.clock.route_minutes("pearls.warped_forest_endermen", 100 + 20 * 60 * 5) == 5.0
    assert "pearls.endermen_budget" in sup.clock.remaining(sup_view(100))


def test_level_three_without_a_successor_leaves_no_route():
    sup, _bus, sink = make_supervisor(start_phase=PhaseId.PEARLS)
    sup.tick(sup_view(0))
    sup.clock.switch_route("pearls.warped_forest_endermen", tick=0, source="fallback")
    sup.clock.switch_route("pearls.overworld_endermen", tick=0, source="fallback")
    sup.clock.abandon_route(tick=10, reason="stall level 3")
    assert sup.clock.active_routes() == ()
    assert of(sink, RouteChanged)[-1].new is None


def test_phase_without_scripted_fallback_replans_at_level_two():
    sup, _bus, sink = make_supervisor(start_phase=PhaseId.FORTRESS)
    window = int(sup.table.phase("fortress").stall_seconds * SEC)
    inv = inventory({"minecraft:blaze_rod": 1})
    sup.tick(sup_view(0, inventory_snapshot=inv, reached=["fortress.objectives_banked"]))
    sup.tick(sup_view(window, inventory_snapshot=inv, reached=["fortress.objectives_banked"]))
    r = sup.tick(sup_view(2 * window, inventory_snapshot=inv, reached=["fortress.objectives_banked"]))
    assert r.stall.level == 2 and r.stall.fallback_id is None and r.replans


def _call(skill="overworld.mine_iron", **params):
    return SkillCall(skill=skill, params=params, tick_budget=100, issued_by=Issuer.ARBITER, stage_epoch=0)


def test_same_call_failing_three_times_is_a_loop():
    sup, _bus, sink = make_supervisor()
    v = sup_view(100)
    call = _call(x=1)
    for i in range(2):
        sup.on_outcome(call, Outcome.failed(call, "core.verification_failed"), v)
    assert not of(sink, LoopDetected)
    sup.on_outcome(call, Outcome.unverified(call), v)
    loops = of(sink, LoopDetected)
    assert len(loops) == 1 and loops[0].failures == 3 and loops[0].skill == "overworld.mine_iron"
    assert ("overworld.mine_iron", '{"x":1}') in sup.loops.cooling(100)
    assert any("loop" in e.reason for e in of(sink, ReplanForced))


def test_different_args_success_and_preemption_do_not_count():
    sup, _bus, sink = make_supervisor()
    v = sup_view(100)
    a, b = _call(x=1), _call(x=2)
    sup.on_outcome(a, Outcome.failed(a, "core.verification_failed"), v)
    sup.on_outcome(b, Outcome.failed(b, "core.verification_failed"), v)
    sup.on_outcome(a, Outcome.cancelled(a, "core.preempted"), v)
    sup.on_outcome(a, Outcome.succeeded(a, [evidence()]), v)
    sup.on_outcome(a, Outcome.failed(a, "core.verification_failed"), v)
    sup.on_outcome(a, Outcome.failed(a, "core.verification_failed"), v)
    assert not of(sink, LoopDetected)


def test_same_call_blocked_partial_three_times_is_a_loop():
    """Live A/B 2026-10-07 (20261007-154250-commander): a PARTIAL motor.blocked walk_to (rocking 1 block
    in a pit) re-issued 15 times; every PARTIAL reset the count. Blocked partials now count; other
    partials still reset it."""
    import rsg.motor.reasons  # noqa: F401 - registers the motor.* reason codes
    from rsg.core.outcome import OutcomeStatus

    sup, _bus, sink = make_supervisor()
    v = sup_view(100)
    call = _call(skill="overworld.walk_to", x=-646.7, z=727.8)

    def partial(reason):
        return Outcome(call_id=call.call_id, skill=call.skill, status=OutcomeStatus.PARTIAL, reason=reason, detail="no progress", evidence=(evidence(),))

    sup.on_outcome(call, partial("motor.blocked"), v)
    sup.on_outcome(call, partial("motor.blocked"), v)
    assert not of(sink, LoopDetected)
    sup.on_outcome(call, partial("motor.blocked"), v)
    loops = of(sink, LoopDetected)
    assert len(loops) == 1 and loops[0].skill == "overworld.walk_to"
    assert ("overworld.walk_to", '{"x":-646.7,"z":727.8}') in sup.loops.cooling(100)
    other = _call(skill="overworld.walk_to", x=1)
    for _ in range(2):
        sup.on_outcome(other, Outcome.failed(other, "motor.blocked"), v)
    sup.on_outcome(other, Outcome(call_id=other.call_id, skill=other.skill, status=OutcomeStatus.PARTIAL, reason="motor.aim_not_converged", evidence=(evidence(),)), v)
    sup.on_outcome(other, Outcome.failed(other, "motor.blocked"), v)
    assert len(of(sink, LoopDetected)) == 1  # a partial for another reason still clears the count


def test_cooldown_expires():
    sup, _bus, _sink = make_supervisor()
    call = _call()
    for _ in range(3):
        sup.on_outcome(call, Outcome.failed(call, "core.verification_failed"), sup_view(0))
    assert sup.loops.cooling(20)
    assert not sup.loops.cooling(int(sup.config.stall.loop_cooldown_s * SEC) + 1)


def test_position_variance_while_moving_cancels_the_call():
    sup, _bus, sink = make_supervisor()
    call = _call("overworld.travel_to", x=500)
    sup.on_call_started(call, sup_view(0))
    window = int(sup.table.anti_stall.position_window_s * SEC)
    report = None
    for t in range(0, window + 40, 20):
        pos = Vec3(1.0 + (t % 3) * 0.5, 64.0, 2.0)  # jittering in place
        report = sup.tick(sup_view(t, dimension=Dimension.OVERWORLD, position=pos))
        if report.loop:
            break
    assert report is not None and report.loop is not None and report.loop.kind == "position_variance"
    assert report.cancel_running == "supervisor.loop"
    assert of(sink, LoopDetected)[-1].failures == 0


def test_moving_skill_that_moves_is_fine_and_non_movement_skills_are_ignored():
    sup, _bus, sink = make_supervisor()
    call = _call("overworld.travel_to", x=500)
    sup.on_call_started(call, sup_view(0))
    window = int(sup.table.anti_stall.position_window_s * SEC)
    for t in range(0, window + 200, 20):
        sup.tick(sup_view(t, dimension=Dimension.OVERWORLD, position=Vec3(t / 20 * 4.0, 64, 0)))
    assert not of(sink, LoopDetected)
    sup.on_outcome(call, Outcome.cancelled(call), sup_view(window + 200))
    sup2, _b, sink2 = make_supervisor()
    still = _call("portal.cast")
    sup2.on_call_started(still, sup_view(0))
    for t in range(0, window + 200, 20):
        sup2.tick(sup_view(t, dimension=Dimension.OVERWORLD, position=Vec3(0, 64, 0)))
    assert not of(sink2, LoopDetected)


def test_stall_fallback_action_is_queued_as_stall_source():
    sup, _bus, _sink = make_supervisor(start_phase=PhaseId.NETHER_SEARCH)
    window = int(sup.table.phase("nether_search").stall_seconds * SEC)
    sup.tick(sup_view(0))
    sup.tick(sup_view(window))
    r = sup.tick(sup_view(2 * window))
    assert any(a.source is ActionSource.STALL and a.skill == "nether.search_step_out" and a.params == {"step_blocks": 432} for a in r.actions)


def test_missing_goal_graph_never_counts_inventory_as_progress():
    """Potato farming with no knowledge data: rising counts must not reset the stall windows."""
    from rsg.supervisor import ExitGateChecker
    from rsg.supervisor.testing import default_facts

    class NoGraph(ExitGateChecker):
        def relevant_items(self, phase_spec):
            return None

        def check(self, *a, **kw):
            return None

    sup, _bus, sink = make_supervisor(exit_gates=NoGraph(default_facts()))
    window = int(sup.table.phase("overworld_kit").stall_seconds * SEC)
    levels = []
    for k in range(4):
        r = sup.tick(sup_view(k * window, inventory_snapshot=inventory({"minecraft:potato": 10 + 20 * k})))
        if r.stall:
            levels.append(r.stall.level)
    assert levels == [1, 2, 3]


def test_interrupted_failures_are_not_loops():
    sup, _bus, sink = make_supervisor()
    call = SkillCall(skill="overworld.mine_iron", tick_budget=100, issued_by=Issuer.ARBITER, stage_epoch=0)
    for t in range(5):
        sup.on_outcome(call, Outcome.failed(call, "core.verification_failed", "x"), sup_view(t * 20), interrupted=True)
        sup.on_outcome(call, Outcome.failed(call, "core.world_paused", "paused under it"), sup_view(t * 20 + 10))
    assert not of(sink, LoopDetected)

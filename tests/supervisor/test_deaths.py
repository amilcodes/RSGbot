"""Death attribution and the answer to each death (recovery, re-entry, re-plan)."""

from rsg.core.events import DeadlineExpired, Death, FallbackTriggered, ReplanForced
from rsg.core.knowledge import PhaseId
from rsg.core.observation import DeathCause, DeathInfo, F3Readout, ScreenState, ScreenType
from rsg.core.outcome import Issuer, Outcome, SkillCall
from rsg.core.units import Dimension, Vec3
from rsg.supervisor import ActionSource
from rsg.supervisor.events import DeathAttributed
from rsg.supervisor.testing import evidence, make_spec, make_supervisor, sup_view


def of(sink, cls):
    return [e for e in sink.events if isinstance(e, cls)]


def alive(t, dim=Dimension.NETHER, pos=Vec3(40, 70, 5), **kw):
    return sup_view(t, f3=F3Readout(dimension=dim, xyz=pos), screen=ScreenState(screen=ScreenType.IN_GAME), death=DeathInfo(dead=False), **kw)


def dead(t, cause=DeathCause.MOB, **kw):
    return sup_view(t, death=DeathInfo(dead=True, cause=cause), screen=ScreenState(screen=ScreenType.DEATH), **kw)


def run(sup, views):
    reports = []
    for v in views:
        reports.append(sup.tick(v, force=True))
    return reports


def test_recoverable_death_queues_death_recovery_after_respawn():
    sup, _bus, sink = make_supervisor(start_phase=PhaseId.PEARLS)
    reps = run(sup, [alive(0), dead(20), dead(40), alive(60), alive(80)])
    assert reps[2].died and reps[2].cancel_running == "core.death"
    assert sup.deaths.dead is False
    acts = [a for a in sup.actions.pending() if a.source is ActionSource.DEATH]
    assert [a.skill for a in acts] == ["survival.death_recovery"] and not acts[0].phase_bound
    att = of(sink, DeathAttributed)[-1]
    assert att.cause == "mob" and att.dimension == "minecraft:the_nether" and att.recoverable and att.action == "death_recovery"
    assert any(f.fallback_id == "core.death_recovery" for f in of(sink, FallbackTriggered))
    rec = sup.death_records()[0]
    assert rec.phase == "pearls" and rec.position == (40.0, 70.0, 5.0) and rec.recoverable and rec.recovered is None


def test_lava_death_is_unrecoverable_and_replans():
    sup, _bus, sink = make_supervisor(start_phase=PhaseId.PEARLS)
    run(sup, [alive(0), dead(20, DeathCause.LAVA), dead(40, DeathCause.LAVA), alive(60), alive(80)])
    assert not [a for a in sup.actions.pending() if a.source is ActionSource.DEATH]
    att = of(sink, DeathAttributed)[-1]
    assert att.recoverable is False and att.action == "replan"
    assert any("spare-kit" in e.reason for e in of(sink, ReplanForced))
    assert sup.death_records()[0].recovered is False


def test_void_death_too():
    sup, _bus, sink = make_supervisor(start_phase=PhaseId.END_ARRIVAL)
    run(sup, [alive(0, Dimension.END), dead(20, DeathCause.VOID), dead(40, DeathCause.VOID), alive(60, Dimension.OVERWORLD), alive(80, Dimension.OVERWORLD)])
    assert of(sink, DeathAttributed)[-1].recoverable is False


def test_end_death_outside_dragon_phase_forces_reentry():
    sup, _bus, sink = make_supervisor(start_phase=PhaseId.END_ARRIVAL)
    run(sup, [alive(0, Dimension.END, Vec3(100, 50, 0)), dead(20), dead(40)])
    assert sup.ctx.end_death_pending
    run(sup, [alive(60, Dimension.OVERWORLD), alive(80, Dimension.OVERWORLD)])
    assert [a.skill for a in sup.actions.pending() if a.source is ActionSource.DEATH] == ["endgame.respawn_and_reenter"]


def test_end_death_in_dragon_phase_goes_through_the_deadline_once():
    sup, _bus, sink = make_supervisor(start_phase=PhaseId.DRAGON)
    run(sup, [alive(0, Dimension.END, Vec3(0, 64, 0)), dead(20), dead(40)])
    assert [e.deadline_id for e in of(sink, DeadlineExpired)] == ["dragon.death"]
    run(sup, [alive(60, Dimension.OVERWORLD), alive(80, Dimension.OVERWORLD)])
    acts = [a.skill for a in sup.actions.pending()]
    assert acts.count("endgame.respawn_and_reenter") == 1
    assert of(sink, DeathAttributed)[-1].action == "deadline"
    # re-entering the End clears the pending death
    run(sup, [alive(100, Dimension.END, Vec3(100, 50, 0))])
    assert not sup.ctx.end_death_pending


def test_core_death_event_opens_an_episode():
    sup, bus, sink = make_supervisor(start_phase=PhaseId.FORTRESS)
    bus.publish(Death(cause="explosion", dimension="minecraft:the_nether", position=(1.0, 2.0, 3.0), phase="fortress", recoverable=True))
    r = sup.tick(sup_view(0), force=True)
    assert r.died and sup.deaths.dead
    ep = sup.deaths.current
    assert ep.cause is DeathCause.EXPLOSION and ep.position == Vec3(1.0, 2.0, 3.0)
    # the death screen views that follow belong to the same episode
    run(sup, [dead(20, DeathCause.EXPLOSION), dead(40, DeathCause.EXPLOSION)])
    assert len(sup.deaths.episodes) == 1


def test_corpse_run_skipped_when_the_despawn_clock_is_too_short():
    sup, _bus, sink = make_supervisor(start_phase=PhaseId.PEARLS)
    short = {"worldmodel.death_point": {"items_lost": False, "despawned": False, "despawn_ticks_remaining": 400}}
    run(sup, [alive(0), dead(20), dead(40), alive(60, extras=short), alive(80, extras=short)])
    att = of(sink, DeathAttributed)[-1]
    assert att.recoverable is False and att.action == "replan" and "corpse-run margin" in att.detail


def test_recovery_outcome_marks_the_record():
    sup, _bus, _sink = make_supervisor(start_phase=PhaseId.PEARLS)
    run(sup, [alive(0), dead(20), dead(40), alive(60), alive(80)])
    action = next(a for a in sup.actions.pending() if a.skill == "survival.death_recovery")
    call = SkillCall(skill="survival.death_recovery", tick_budget=100, issued_by=Issuer.SUPERVISOR, stage_epoch=sup.stage_epoch)
    sup.on_outcome(call, Outcome.succeeded(call, [evidence()]), alive(100), spec=make_spec("survival.death_recovery"), action=action)
    assert sup.death_records()[0].recovered is True
    assert not [a for a in sup.actions.pending() if a.skill == "survival.death_recovery"]


def test_respawn_due_after_the_death_screen_settles():
    sup, _bus, _sink = make_supervisor()
    run(sup, [dead(0), dead(20)])
    assert sup.deaths.respawn_due(dead(20))


def test_supervisor_forces_nothing_else_while_dead():
    sup, _bus, _sink = make_supervisor(start_phase=PhaseId.FORTRESS)
    from rsg.core.observation import HudState

    reps = run(sup, [dead(0, hud=HudState(health=0, hunger=5)), dead(20, hud=HudState(health=0, hunger=5)), dead(40, hud=HudState(health=0, hunger=5))])
    assert not [a for a in sup.actions.pending() if a.source is ActionSource.INVARIANT]
    assert reps[-1].stall is None


# --- review fixes ------------------------------------------------------------------------------------------------------


def test_one_frame_seen_twice_never_confirms_a_death():
    sup, _bus, _sink = make_supervisor(start_phase=PhaseId.PEARLS)
    sup.tick(alive(0), force=True)
    d = dead(20)
    r1 = sup.tick(d, force=True)
    r2 = sup.tick(d, force=True)  # the executive re-reads the frame the monitor already ticked
    assert not r1.died and not r2.died and not sup.deaths.dead and sup.deaths.episodes == []
    assert not sup.deaths.respawn_due(d)


def test_one_alive_frame_seen_twice_does_not_end_the_episode():
    sup, _bus, _sink = make_supervisor(start_phase=PhaseId.PEARLS)
    run(sup, [alive(0), dead(20), dead(40)])
    a = alive(60)
    r1, r2 = sup.tick(a, force=True), sup.tick(a, force=True)
    assert r1.death is None and r2.death is None and sup.deaths.dead


def _lava_pool(pos):
    from rsg.core.ledger import CoordKind
    from rsg.supervisor.testing import coord

    return coord(CoordKind.LAVA_POOL, Dimension.NETHER, pos, entry_id="lava-1")


def test_unknown_cause_near_recorded_lava_is_not_chased():
    sup, _bus, sink = make_supervisor(start_phase=PhaseId.PEARLS)
    lava = [_lava_pool(Vec3(42, 70, 6))]
    run(sup, [alive(0), dead(20, DeathCause.UNKNOWN), dead(40, DeathCause.UNKNOWN), alive(60, coords=lava), alive(80, coords=lava)])
    att = of(sink, DeathAttributed)[-1]
    assert att.action == "replan" and not att.recoverable and "lava/void not ruled out" in att.detail
    assert not [a for a in sup.actions.pending() if a.source is ActionSource.DEATH]


def test_unknown_cause_without_a_position_is_not_chased():
    sup, _bus, sink = make_supervisor(start_phase=PhaseId.PEARLS)
    run(sup, [dead(20, DeathCause.UNKNOWN), dead(40, DeathCause.UNKNOWN), alive(60), alive(80)])
    assert of(sink, DeathAttributed)[-1].action == "replan"


def test_unknown_cause_chased_when_the_world_model_says_items_survived():
    sup, _bus, sink = make_supervisor(start_phase=PhaseId.PEARLS)
    lava = [_lava_pool(Vec3(42, 70, 6))]
    dp = {"worldmodel.death_point": {"items_lost": False, "despawned": False, "despawn_ticks_remaining": 5000}}
    run(sup, [alive(0), dead(20, DeathCause.UNKNOWN), dead(40, DeathCause.UNKNOWN), alive(60, coords=lava, extras=dp), alive(80, coords=lava, extras=dp)])
    assert of(sink, DeathAttributed)[-1].action == "death_recovery"


def test_unknown_cause_far_from_any_lava_record_is_chased():
    sup, _bus, sink = make_supervisor(start_phase=PhaseId.PEARLS)
    far = [_lava_pool(Vec3(400, 70, 6))]
    run(sup, [alive(0), dead(20, DeathCause.UNKNOWN), dead(40, DeathCause.UNKNOWN), alive(60, coords=far), alive(80, coords=far)])
    assert of(sink, DeathAttributed)[-1].action == "death_recovery"


def test_missing_despawn_clock_uses_the_pessimistic_fact_clock():
    sup, _bus, sink = make_supervisor(start_phase=PhaseId.PEARLS)
    total = int(sup.facts.num("items.despawn_ticks_loaded"))
    unknown_clock = {"worldmodel.death_point": {"items_lost": False, "despawned": False, "despawn_ticks_remaining": None}}
    late = 20 + total - 100  # respawn seen with only 5 s of loaded time left
    run(sup, [alive(0), dead(20), dead(40), alive(late, extras=unknown_clock), alive(late + 20, extras=unknown_clock)])
    att = of(sink, DeathAttributed)[-1]
    assert att.action == "replan" and "pessimistic despawn clock" in att.detail


def test_missing_despawn_fact_never_starts_a_corpse_run():
    from rsg.core.errors import FactNotFound
    from rsg.core.events import NotConfiguredEncountered

    sup, _bus, sink = make_supervisor(start_phase=PhaseId.PEARLS)
    real = sup.ctx.facts

    class NoDespawn:
        def __getattr__(self, name):
            return getattr(real, name)

        def num(self, fact_id):
            if fact_id == "items.despawn_ticks_loaded":
                raise FactNotFound(fact_id)
            return real.num(fact_id)

    sup.ctx.facts = NoDespawn()
    run(sup, [alive(0), dead(20), dead(40), alive(60), alive(80)])
    att = of(sink, DeathAttributed)[-1]
    assert att.action == "replan" and "unknown clock" in att.detail
    assert any(e.component == "supervisor.deaths" for e in of(sink, NotConfiguredEncountered))
    assert not [a for a in sup.actions.pending() if a.source is ActionSource.DEATH]

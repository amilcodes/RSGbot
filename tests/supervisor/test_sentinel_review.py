"""Regression tests for the danger sentinel's adversarial review (2026-10-07; docs/DECISIONS.md
"[sentinel] adversarial review"). One test (or a small group) per defect found:

1. a single F3 misread or a downward teleport fired a FALL (and the water clutch poured water
   at the feet of a standing player); the watchdog's own ``alarm.falling`` hit had the same hole;
2. a danger fired while the running call was already that danger's own first aid (cancel, re-run,
   freeze, planner call);
3. per-step policy calls (``direct.prims``) and the Commander's use / place ops raised THINK
   inventory notes and lava-ahead first aids for deliberate actions;
4. with the operator holding the body (kill switch, halt) or an operator pause, the first aid's
   resume undid the operator pause and fought for the body;
5. a more severe danger seen before the queued first aid started waited behind it;
6. a false alarm (first aid: "no threat") still froze the world and forced a planner call;
7. over the freeze limit, a held non-sentinel pause alarm was dropped (flag-off parity).
"""

import asyncio

import rsg.motor.reflexes.skills  # noqa: F401 - registers the reflex reason codes used below
from rsg.core.bodylock import Priority
from rsg.core.clock import PauseReason
from rsg.core.events import PauseStarted, ReplanForced, SkillStarted
from rsg.core.outcome import Issuer, Outcome
from rsg.core.units import Vec3
from rsg.supervisor.sentinel import SentinelConfig
from rsg.supervisor.sentinel.events import SentinelFired, SentinelResponded
from rsg.supervisor.sentinel.sentinel import DangerSentinel
from rsg.motor.physics import max_fall_drop
from rsg.supervisor.sentinel.signals import FallTracker, Threat
from rsg.supervisor.sentinel.testing import f3, free_fall, hb, hit, hud, lava_hz, under_feet_fluid, view
from rsg.supervisor.testing import ScriptedSkill, make_spec

from .test_sentinel_executive import finish, frames, of, ok_skill, rig, slow_walk, start_walk

ON = SentinelConfig(enabled=True)


def run(s, frames_, running=None):
    out = []
    for fr in frames_:
        v, hits = fr if isinstance(fr, tuple) else (fr, ())
        d, _ = s.update(v, hits, running=running)
        if d is not None:
            out.append(d)
    return out


# --- 1. falls: physics check ------------------------------------------------------------------------------------------


def test_max_fall_drop_matches_vanilla_free_fall():
    ys = free_fall(100.0, 10)
    assert abs(max_fall_drop(0.0, 10) - (100.0 - ys[-1][1])) < 1e-9
    assert max_fall_drop(3.92, 5) <= 5 * 3.92 + 1e-9  # capped at terminal speed


def test_a_single_f3_misread_from_standing_is_not_a_fall():
    s = DangerSentinel(ON)
    ys = [64.0, 64.0, 61.0, 64.0, 64.0]  # one wrong digit at a 4-tick capture interval
    assert run(s, [view(100 + 4 * i, f3=f3(y=y)) for i, y in enumerate(ys)]) == []
    assert s.fall.implausible == 1


def test_the_watchdogs_fall_alarm_on_a_misread_frame_is_dropped():
    s = DangerSentinel(ON)
    s.update(view(100, f3=f3(y=64.0)))
    s.update(view(104, f3=f3(y=64.0)))
    d, rest = s.update(view(108, f3=f3(y=59.5)), [hit("alarm.falling", 108, "falling 4.5 blocks")])
    assert d is None and rest == []  # consumed, not answered
    assert s.counts.get("suppressed.fall.implausible_alarm") == 1


def test_a_pearl_landing_lower_is_not_a_fall():
    s = DangerSentinel(ON)
    frames_ = [view(200, f3=f3(y=80.0)), view(204, f3=f3(y=80.0)), view(208, f3=f3(y=70.0)), view(212, f3=f3(y=70.0))]
    assert run(s, frames_) == []


def test_real_falls_still_fire_at_every_capture_interval():
    for every in (1, 3, 4, 8, 12):
        s = DangerSentinel(ON)
        frames_ = [view(1000, f3=f3(y=90.0))] + [view(1001 + t, f3=f3(y=y)) for t, y in free_fall(90.0, 40)[::every]]
        ds = run(s, frames_)
        assert [d.threat for d in ds] == [Threat.FALL], every
        assert ds[0].tick - 1001 <= max(12, 2 * every), every


def test_an_underestimated_interval_delays_a_fall_by_one_capture_at_most():
    # the IGT estimate says 2 ticks passed where 8 did: the first descending sample looks impossible
    t = FallTracker(3.5, 0.45, 24.0, 0.7)
    ys = free_fall(90.0, 40)
    t.update(view(6, f3=f3(y=90.0)))
    t.update(view(10, f3=f3(y=90.0)))  # standing: the speed is known (0)
    assert t.update(view(12, f3=f3(y=ys[8][1]))) is None and t.last_state == "implausible"
    sig = t.update(view(16, f3=f3(y=ys[14][1])))
    assert sig is not None and sig.sig.name == "PRESENT"


# --- 2. already handling -------------------------------------------------------------------------------------------


def test_no_fire_while_the_running_call_is_the_threats_own_first_aid():
    low = [view(10, hud=hud(8.0)), view(11, hud=hud(8.0))]
    assert run(DangerSentinel(ON), low, running="survival.seal_and_eat") == []
    assert run(DangerSentinel(ON), low, running="survival.eat") == []
    # "threat" contains "eat": the globs must not match the threat response
    assert [d.threat for d in run(DangerSentinel(ON), low, running="survival.threat_response")] == [Threat.LOW_HEALTH]
    fire = [view(10, hud=hud(on_fire=True)), view(11, hud=hud(on_fire=True))]
    assert run(DangerSentinel(ON), fire, running="reflex.extinguish") == []


def test_a_fallback_aid_running_is_no_answer_to_standing_in_lava():
    lava = [view(10, hud=hud(lava=True))]
    assert [d.threat for d in run(DangerSentinel(ON), lava, running="reflex.extinguish")] == [Threat.LAVA_IN]


# --- 3. per-step policy / Commander ops ------------------------------------------------------------------------------


def test_direct_policy_item_use_is_no_think_note():
    s = DangerSentinel(ON)
    frames_ = [view(10, hud=hb("minecraft:white_bed", "minecraft:stone_pickaxe"))] + [view(11 + i, hud=hb("minecraft:stone_pickaxe")) for i in range(5)]
    assert run(s, frames_[:1], running=None) == []
    assert run(s, frames_[1:], running="direct.prims") == []
    s2 = DangerSentinel(ON)
    run(s2, frames_[:1], running=None)
    assert [d.threat for d in run(s2, frames_[1:], running="commander.place")] == []
    s3 = DangerSentinel(ON)
    run(s3, frames_[:1], running=None)
    assert [d.threat for d in run(s3, frames_[1:], running="overworld.walk_to")] == [Threat.INVENTORY_CHANGE]


def test_direct_policy_lava_ahead_is_its_own_gate_but_lava_below_still_fires():
    near = [view(10, hazards=[lava_hz(1.0, Vec3(3, 63, 0))]), view(11, hazards=[lava_hz(1.0, Vec3(3, 63, 0))])]
    assert run(DangerSentinel(ON), near, running="direct.prims") == []
    below = [view(10, f3=under_feet_fluid()), view(11, f3=under_feet_fluid())]
    assert [d.threat for d in run(DangerSentinel(ON), below, running="direct.prims")] == [Threat.LAVA_BELOW]


# --- 4. operator first -----------------------------------------------------------------------------------------------


def _ran(r):
    return [e.skill for e in of(r, SkillStarted)]


async def test_operator_lease_means_no_first_aid_no_freeze_no_note():
    r = rig()
    ex = r.executive
    op = await ex.lock.acquire("operator.kill", Priority.OPERATOR)
    try:
        for t in (10, 11):
            r.set_view(view(t, hud=hud(on_fire=True)))
            await asyncio.wait_for(ex._alarms([], r.harness.views.latest(), inline=True), 5)  # a regression hangs on the lock
    finally:
        op.release()
    fired = of(r, SentinelFired)
    resp = of(r, SentinelResponded)
    assert [f.threat for f in fired] == ["fire"]
    assert resp and resp[-1].skipped[0].startswith("operator:") and not resp[-1].froze
    assert "reflex.extinguish" not in _ran(r) and not of(r, PauseStarted)
    assert not [e for e in of(r, ReplanForced) if e.reason.startswith("DANGER")]
    # re-armed: once the operator lets go the threat is answered on its next frame
    r.set_view(view(12, hud=hud(on_fire=True)))
    await ex._alarms([], r.harness.views.latest(), inline=True)
    assert "reflex.extinguish" in _ran(r)


async def test_operator_pause_is_never_resumed_by_a_first_aid():
    r = rig()
    ex = r.executive
    await ex.pause.pause(PauseReason.OPERATOR)
    assert r.harness.clock.paused
    for t in (10, 11):
        r.set_view(view(t, hud=hud(on_fire=True)))
        await asyncio.wait_for(ex._alarms([], r.harness.views.latest(), inline=True), 5)
    assert r.harness.clock.paused  # still the operator's pause
    assert "reflex.extinguish" not in _ran(r)
    assert of(r, SentinelResponded)[-1].skipped == ["operator: operator pause"]


# --- 5. most severe first ---------------------------------------------------------------------------------------------


async def test_a_worse_danger_seen_while_waiting_for_the_gate_runs_first():
    from rsg.runner.executive import RunnerExecutive

    log = []
    r = rig(slow_walk(log), log=log)
    ex = r.executive
    ex.__class__ = RunnerExecutive
    gate = ex.cycle_gate
    release_gate = asyncio.Event()

    async def cycle():
        async with gate:
            call = r.registry.make_call("overworld.walk_to", {}, issued_by=Issuer.ARBITER, stage_epoch=0)
            await ex._execute(call, Priority.SKILL, r.harness.views.latest(), None)
            await release_gate.wait()  # the interrupted cycle is slow to end: the response waits for the gate

    c = asyncio.create_task(cycle())
    for _ in range(50):
        await asyncio.sleep(0.001)
        if ex._running is not None:
            break
    lava = [lava_hz(1.0, Vec3(1, 63, 0))]
    await frames(r, [view(20, hazards=lava), view(21, hazards=lava)])  # lava ahead fires; its response queues on the gate
    ys = [64.0, 63.92, 63.69, 63.31, 62.8, 62.12, 61.3, 60.3, 59.1]
    await frames(r, [view(30 + i, f3=f3(y=y), hazards=lava) for i, y in enumerate(ys)])  # then a fall, before any first aid
    release_gate.set()
    await asyncio.wait_for(c, 5)
    await finish(r)
    resp = of(r, SentinelResponded)[-1]
    assert resp.threats[:2] == ["lava_ahead", "fall"]
    assert [a["skill"] for a in resp.aids][0] == "reflex.water_bucket_save"  # the fall's first aid ran first
    assert any(s.startswith("superseded: fall") for s in resp.skipped)
    assert resp.note.startswith("DANGER fall")
    assert len(of(r, PauseStarted)) == 1


# --- 6. quiet false alarms ----------------------------------------------------------------------------------------------


def no_threat(name):
    async def run_(ctx):
        return Outcome.failed(ctx.call, "reflex.no_threat", "nothing there")

    return ScriptedSkill(make_spec(name), run_)


async def test_a_false_alarm_keeps_its_note_but_does_not_freeze_or_replan():
    import tests.supervisor.test_sentinel_executive as tse

    names = [n for n in tse.REFLEX_NAMES if n != "reflex.lava_ledge_guard"]
    from rsg.supervisor.testing import build_executive

    skills = [ok_skill(n) for n in names] + [no_threat("reflex.lava_ledge_guard")]
    r = build_executive(*skills, view=view(0), config=tse.cfg(True))
    ex = r.executive
    near = [lava_hz(1.0, Vec3(1, 63, 0))]
    for t in (10, 11):
        r.set_view(view(t, hazards=near))
        await ex._alarms([], r.harness.views.latest(), inline=True)
    resp = of(r, SentinelResponded)[-1]
    assert resp.false_alarm and resp.quiet and not resp.froze
    assert not of(r, PauseStarted) and not [e for e in of(r, ReplanForced) if e.reason.startswith("DANGER")]
    assert ex.context_extras["sentinel.notes"][-1] == resp.note and "perception saw no threat" in resp.note


# --- 7. flag-off parity over the rate limit ------------------------------------------------------------------------------


async def test_a_held_pause_alarm_forces_the_note_over_the_freeze_limit():
    log = []
    r = rig(slow_walk(log), log=log, delays={"reflex.extinguish": 0.2}, max_freezes=1)
    ex = r.executive
    ex.sentinel.core.note_freeze(0)  # the freeze budget is spent
    walk = await start_walk(r, log)
    await frames(r, [view(20, hud=hud(on_fire=True)), view(21, hud=hud(on_fire=True))])
    await asyncio.wait_for(walk, 5)
    for _ in range(100):
        await asyncio.sleep(0.005)
        if "start reflex.extinguish" in log:
            break
    v = view(22, hud=hud(on_fire=True))
    await ex._alarms([hit("alarm.low_air", 22, "air 3")], v, inline=False)  # held by the busy sentinel
    await finish(r)
    resp = of(r, SentinelResponded)[-1]
    assert resp.held == ["alarm.low_air"] and resp.froze
    assert "low_air" in resp.note
    assert len([e for e in of(r, ReplanForced) if e.reason.startswith("DANGER")]) == 1

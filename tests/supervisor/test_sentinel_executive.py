"""The danger sentinel inside the Executive (flag on): release -> first aid -> freeze -> note,
for the decision step (inline) and the frame-rate monitor (task) paths, in both tiers;
escalation, need-for-thought triggers, the rate limit, ordering with RunnerExecutive's
cycle gate, and an injected-threat scenario over the real AlarmWatchdog. The flag-off
behaviour is the executive's existing alarm path (tests/supervisor/test_executive.py)."""

import asyncio

from rsg.core.bodylock import Priority
from rsg.core.events import PauseStarted, ReplanForced, SkillFinished, SkillStarted
from rsg.core.observation import Detection, ScreenState, ScreenType, Subtitle, SubtitleDirection
from rsg.core.outcome import Issuer, Outcome, OutcomeStatus
from rsg.core.ruleset import TimingTier
from rsg.core.units import BlockPos, Dimension, Vec3
from rsg.supervisor import ExecutiveConfig, SupervisorConfig
from rsg.supervisor.actions import ActionSource
from rsg.supervisor.sentinel import SentinelConfig
from rsg.supervisor.sentinel.events import SentinelFired, SentinelResponded
from rsg.supervisor.testing import ScriptedSkill, build_executive, evidence, make_spec

from rsg.supervisor.sentinel.testing import f3, hb, hud, lava_hz, under_feet_fluid, view

FAST = ExecutiveConfig(idle_sleep_s=0.0, view_timeout_s=0.0, monitor_poll_s=0.005)


def cfg(enabled=True, **kw):
    return SupervisorConfig(executive=FAST, sentinel=SentinelConfig(enabled=enabled, **kw))


def ok_skill(name, log=None, delay=0.0):
    async def run(ctx):
        if log is not None:
            log.append(f"start {name}")
        if delay:
            await asyncio.sleep(delay)
        if log is not None:
            log.append(f"end {name}")
        return Outcome.succeeded(ctx.call, [evidence(summary=f"{name} done")])

    return ScriptedSkill(make_spec(name), run)


def slow_walk(log=None, seconds=5.0):
    async def run(ctx):
        if log is not None:
            log.append("start walk")
        try:
            await asyncio.sleep(seconds)
        finally:
            if log is not None:
                log.append("end walk")
        return Outcome.succeeded(ctx.call, [evidence(summary="walked")])

    return ScriptedSkill(make_spec("overworld.walk_to"), run)


REFLEX_NAMES = ("reflex.lava_ledge_guard", "reflex.extinguish", "reflex.water_bucket_save", "reflex.break_line_of_sight", "reflex.retreat_and_eat", "survival.threat_response", "survival.seal_and_eat")


def rig(*extra, tier=TimingTier.PAUSE, log=None, enabled=True, delays=None, **kw):
    delays = delays or {}
    skills = [ok_skill(n, log, delays.get(n, 0.0)) for n in REFLEX_NAMES] + list(extra)
    return build_executive(*skills, tier=tier, view=view(0), config=cfg(enabled, **kw))


def of(r, cls):
    return [e for e in r.sink.events if isinstance(e, cls)]


def ran(r):
    return [e.skill for e in of(r, SkillStarted)]


async def start_walk(r, log=None):
    """A long skill call running under the executive (as Executive.step would run it)."""
    ex = r.executive
    call = r.registry.make_call("overworld.walk_to", {}, issued_by=Issuer.ARBITER, stage_epoch=0)
    task = asyncio.create_task(ex._execute(call, Priority.SKILL, r.harness.views.latest(), None))
    for _ in range(50):
        await asyncio.sleep(0.001)
        if ex._running is not None:
            break
    assert ex._running is not None
    return task


async def frames(r, views):
    for v in views:
        r.set_view(v)
        await r.executive.monitor_once(v)


async def finish(r):
    t = r.executive.sentinel._task
    if t is not None:
        await asyncio.wait_for(t, 5)


# --- inline (the decision step) ------------------------------------------------------------------------------------------


async def test_inline_lava_below_first_aid_freeze_and_note():
    r = rig()
    ex = r.executive
    assert ex.sentinel is not None
    v1 = view(10, f3=under_feet_fluid(), hazards=[lava_hz(0.4, Vec3(10, 63, -4))])
    v2 = view(11, f3=under_feet_fluid(), hazards=[lava_hz(0.4, Vec3(10, 63, -4))])
    r.set_view(v1)
    await ex.step()
    assert not of(r, SentinelFired)  # one frame: not confirmed
    assert not [a for a in ex.supervisor.actions.pending() if a.source_id == "alarm.lava_in_view"]  # the watchdog hit was consumed
    r.set_view(v2)
    await ex.step()
    fired = of(r, SentinelFired)
    assert [f.threat for f in fired] == ["lava_below"]
    assert "reflex.lava_ledge_guard" in ran(r)
    resp = of(r, SentinelResponded)[-1]
    assert resp.froze and resp.note.startswith("DANGER lava_below: lava under the feet") and "aid lava_ledge_guard ok" in resp.note
    assert any(p.reason == "alarm" for p in of(r, PauseStarted))
    assert any(e.reason == resp.note for e in of(r, ReplanForced))
    # the executive's own alarm path stayed out: no lava advisory, no second re-plan for the lava alarm
    assert not [e for e in of(r, ReplanForced) if "alarm.lava_in_view" in e.reason]
    assert ex.context_extras["sentinel.notes"][-1] == resp.note


async def test_flag_off_leaves_the_existing_alarm_path():
    r = rig(enabled=False)
    ex = r.executive
    assert ex.sentinel is None
    v = view(10, f3=under_feet_fluid(), hazards=[lava_hz(0.4, Vec3(10, 63, -4))])
    r.set_view(v)
    await ex._alarms(ex.supervisor.watchdog.check(v), v, inline=True)
    assert [a.skill for a in ex.supervisor.actions.pending() if a.source is ActionSource.ALARM] == ["reflex.lava_ledge_guard"]
    assert any("alarm.lava_in_view" in e.reason for e in of(r, ReplanForced))
    assert not of(r, SentinelFired)


# --- monitor path (a call is running) ----------------------------------------------------------------------------------


async def test_monitor_fire_releases_the_running_call_then_first_aid_then_freeze():
    log = []
    r = rig(slow_walk(log), log=log)
    ex = r.executive
    walk = await start_walk(r, log)
    await frames(r, [view(20, hud=hud(on_fire=True)), view(21, hud=hud(on_fire=True))])
    out, _ = await asyncio.wait_for(walk, 5)
    await finish(r)
    assert out.status is OutcomeStatus.CANCELLED and out.reason == "core.preempted"  # keys released by the REFLEX lease
    assert log.index("end walk") < log.index("start reflex.extinguish")  # the first aid starts once the call unwound
    resp = of(r, SentinelResponded)[-1]
    assert resp.threats == ["fire"] and resp.froze and resp.release_ms is not None and resp.release_ms < 100
    assert r.harness.clock.paused  # frozen until the next decision
    assert resp.note.startswith("DANGER fire: on fire (HUD overlay); aid extinguish ok")
    assert "release_all" in r.actuator.names()


async def test_a_more_severe_danger_cancels_a_running_first_aid():
    log = []
    r = rig(slow_walk(log), log=log, delays={"reflex.lava_ledge_guard": 2.0})
    walk = await start_walk(r, log)
    lava = [lava_hz(1.0, Vec3(1, 63, 0))]
    await frames(r, [view(20, hazards=lava), view(21, hazards=lava)])
    await asyncio.wait_for(walk, 5)
    for _ in range(100):
        await asyncio.sleep(0.005)
        if "start reflex.lava_ledge_guard" in log:
            break
    # falling while backing off: fall frames arrive through the monitor
    ys = [64.0, 63.92, 63.69, 63.31, 62.8, 62.12, 61.3, 60.3, 59.1]
    await frames(r, [view(30 + i, f3=f3(y=y), hazards=lava) for i, y in enumerate(ys)])
    await finish(r)
    fired = of(r, SentinelFired)
    assert [f.threat for f in fired] == ["lava_ahead", "fall"] and fired[1].escalated
    resp = of(r, SentinelResponded)[-1]
    assert [a["skill"] for a in resp.aids] == ["reflex.lava_ledge_guard", "reflex.water_bucket_save"]
    assert resp.aids[0]["status"] == "cancelled"
    assert resp.note.startswith("DANGER fall: falling") and "then lava_ahead" in resp.note
    assert len(of(r, PauseStarted)) == 1 and len([e for e in of(r, ReplanForced) if e.reason.startswith("DANGER")]) == 1


async def test_chained_first_aid_lava_then_fire_one_freeze_one_note():
    r = rig()
    ex = r.executive
    both = dict(f3=under_feet_fluid(), hud=hud(on_fire=True))
    r.set_view(view(10, **both))
    await ex.step()
    # after the lava first aid the newest frame still shows fire: its first aid runs before the freeze
    r.set_view(view(11, **both))
    fresh = iter([view(11, **both)] + [view(t, hud=hud(on_fire=True)) for t in range(12, 40)])

    async def next_view(after_seq, timeout_s=None):  # a new capture each time (StaticViews repeats one)
        v = next(fresh)
        r.set_view(v)
        return v

    r.harness.views.next_view = next_view
    await ex.step()
    resp = of(r, SentinelResponded)[-1]
    assert resp.threats == ["lava_below", "fire"]
    assert [a["skill"] for a in resp.aids] == ["reflex.lava_ledge_guard", "reflex.extinguish"]
    assert len(of(r, PauseStarted)) == 1
    assert "then fire aid extinguish ok" in resp.note


async def test_thought_trigger_releases_freezes_and_notes_without_first_aid():
    log = []
    r = rig(slow_walk(log), log=log)
    walk = await start_walk(r, log)
    scr = ScreenState(screen=ScreenType.UNKNOWN)
    await frames(r, [view(40, screen=scr), view(41, screen=scr)])
    out, _ = await asyncio.wait_for(walk, 5)
    await finish(r)
    assert out.status is OutcomeStatus.CANCELLED
    resp = of(r, SentinelResponded)[-1]
    assert resp.aids == [] and resp.froze and resp.note.startswith("THINK unknown_screen")
    assert not [s for s in ran(r) if s.startswith("reflex.")]


async def test_realtime_tier_first_aid_and_note_but_no_freeze():
    r = rig(tier=TimingTier.REALTIME)
    ex = r.executive
    for t in (10, 11):
        r.set_view(view(t, hud=hud(on_fire=True)))
        await ex._alarms([], r.harness.views.latest(), inline=True)
    resp = of(r, SentinelResponded)[-1]
    assert not resp.froze and not of(r, PauseStarted)
    assert "reflex.extinguish" in ran(r) and resp.note.startswith("DANGER fire")


async def test_rate_limit_keeps_first_aid_and_withholds_the_fourth_note():
    r = rig()
    ex = r.executive
    scenes = [dict(hud=hud(on_fire=True)), dict(hud=hud(8.0)), dict(f3=under_feet_fluid()), dict(hazards=[lava_hz(1.0, Vec3(30, 63, 30))])]
    t = 10
    for sc in scenes:
        for _ in range(2):
            r.set_view(view(t, **sc))
            await ex._alarms([], r.harness.views.latest(), inline=True)
            await ex._ensure_running("test")  # the decision after the freeze resumes the world
            t += 1
        t += 20
    notes = [e.reason for e in of(r, ReplanForced) if e.reason.startswith("DANGER")]
    assert len(notes) == 3
    assert ran(r).count("reflex.lava_ledge_guard") == 2  # lava below and lava ahead both got first aid
    assert len(of(r, PauseStarted)) == 3


async def test_runner_executive_response_holds_the_cycle_gate():
    from rsg.runner.executive import RunnerExecutive

    log = []
    r = rig(slow_walk(log), log=log)
    ex = r.executive
    ex.__class__ = RunnerExecutive
    gate = ex.cycle_gate

    async def cycle():
        async with gate:  # what RunnerExecutive.step holds while its call runs
            call = r.registry.make_call("overworld.walk_to", {}, issued_by=Issuer.ARBITER, stage_epoch=0)
            await ex._execute(call, Priority.SKILL, r.harness.views.latest(), None)
            log.append("cycle end")

    c = asyncio.create_task(cycle())
    for _ in range(50):
        await asyncio.sleep(0.001)
        if ex._running is not None:
            break
    await frames(r, [view(20, hud=hud(on_fire=True)), view(21, hud=hud(on_fire=True))])
    await ex.sentinel.settle()  # a no-op under RunnerExecutive (the gate orders it)

    async def next_cycle():
        async with gate:
            log.append(f"next cycle (paused={r.harness.clock.paused})")

    n = asyncio.create_task(next_cycle())
    await asyncio.wait_for(asyncio.gather(c, n), 5)
    await finish(r)
    assert log.index("cycle end") < log.index("start reflex.extinguish") < log.index("end reflex.extinguish")
    assert log.index("end reflex.extinguish") < log.index("next cycle (paused=True)")


async def test_plain_executive_step_waits_for_the_response():
    log = []
    r = rig(slow_walk(log), log=log, delays={"reflex.extinguish": 0.1})
    ex = r.executive
    walk = await start_walk(r, log)
    await frames(r, [view(20, hud=hud(on_fire=True)), view(21, hud=hud(on_fire=True))])
    await asyncio.wait_for(walk, 5)
    seen = []
    orig = ex._next_view

    async def spy():
        t = ex.sentinel._task
        seen.append(t is None or t.done())
        return await orig()

    ex._next_view = spy
    r.set_view(view(22))
    await ex.step()
    assert seen == [True] and "end reflex.extinguish" in log


# --- an injected-threat scenario over the real watchdog ---------------------------------------------------------------


def ghast_sub():
    return [Subtitle(text="Ghast shoots", key="entity.ghast.shoot", direction=SubtitleDirection.LEFT, age_s=0.1)]


def piglin_sub():
    return [Subtitle(text="Piglin snorts angrily", key="entity.piglin.angry", direction=SubtitleDirection.RIGHT, age_s=0.1)]


async def test_injected_threat_timeline_one_response_per_episode_no_freeze_spam():
    """60 s of play with injected threats, every frame through the real AlarmWatchdog and the
    executive's alarm handler (as Executive.step does): lava pops and far lava, a lava pool
    walked up to and stood beside, a ghast volley, an angry piglin, a low-health stretch, a
    fortress wall, and a fall. Expect exactly one response per real episode, in order; pops,
    far lava and repeated subtitles do not freeze; non-sentinel alarms still reach the
    executive's own path."""
    r = rig()
    ex = r.executive
    nb = f3(dim=Dimension.NETHER, block=BlockPos(5, 70, 5), block_id="minecraft:nether_bricks")
    fall_ys = [70.0, 69.92, 69.69, 69.31, 68.8, 68.12, 67.3, 66.3, 65.1, 63.8, 62.4]
    tl = []
    t = 0
    for i in range(60):  # 6 s: lava pops at 3-7 blocks with one-frame blips at 1.5
        tl.append(view(t, hazards=[lava_hz(1.5 if i % 9 == 0 else 3.0 + i % 5, Vec3(4, 63, 0))]))
        t += 2
    for _ in range(80):  # 8 s standing 1.2 blocks from a pool: one episode
        tl.append(view(t, hazards=[lava_hz(1.2, Vec3(40, 63, 40))]))
        t += 2
    for _ in range(30):
        tl.append(view(t))
        t += 2
    for i in range(40):  # a ghast volley: subtitles every frame for 8 s (the watchdog refires every 3 s)
        tl.append(view(t, subtitles=ghast_sub(), f3=f3(dim=Dimension.NETHER)))
        t += 4
    for _ in range(40):
        tl.append(view(t, f3=f3(dim=Dimension.NETHER)))
        t += 4
    for _ in range(20):  # an angry piglin
        tl.append(view(t, subtitles=piglin_sub(), f3=f3(dim=Dimension.NETHER)))
        t += 4
    for _ in range(60):  # quiet for the aggro episode to clear
        tl.append(view(t, f3=f3(dim=Dimension.NETHER)))
        t += 4
    for _ in range(40):  # low health stretch
        tl.append(view(t, hud=hud(7.0), f3=f3(dim=Dimension.NETHER)))
        t += 4
    for _ in range(10):
        tl.append(view(t, hud=hud(18.0), f3=f3(dim=Dimension.NETHER)))
        t += 4
    for _ in range(30):  # walking along a fortress wall
        tl.append(view(t, f3=nb))
        t += 4
    for _ in range(80):  # quiet: every episode clears and the rate-limit window passes
        tl.append(view(t))
        t += 4
    for y in fall_ys:
        tl.append(view(t, f3=f3(y=y), hud=hb("minecraft:water_bucket")))
        t += 1
    for v in tl:
        r.set_view(v)
        hits = ex.supervisor.watchdog.check(v)
        await ex._alarms(hits, v, inline=True)
        await ex._ensure_running("timeline")  # the decision after a freeze resumes the world
    resp = of(r, SentinelResponded)
    assert [x.threats[0] for x in resp] == ["lava_ahead", "fireball", "aggro", "low_health", "structure", "fall"], [x.note for x in resp]
    notes = [e.reason for e in of(r, ReplanForced) if e.reason.startswith(("DANGER", "THINK"))]
    assert len(notes) == 6
    # one more alarm pause: the 20 -> 7 health drop is also the executive's own unexplained-damage alarm
    # (threat response advisory), which the sentinel does not own
    others = [e.reason for e in of(r, ReplanForced) if e.reason.startswith("alarm ")]
    assert len(others) == 1 and "alarm.health_drop" in others[0]
    assert len([p for p in of(r, PauseStarted) if p.reason == "alarm"]) == 7
    by = {x.threats[0]: x for x in resp}
    assert by["aggro"].aids[0]["skill"] == "survival.threat_response"
    assert by["fireball"].aids[0]["skill"] == "reflex.break_line_of_sight"
    assert by["low_health"].aids[0]["skill"] == "survival.seal_and_eat"
    assert by["fall"].aids[0]["skill"] == "reflex.water_bucket_save"
    assert by["structure"].note.startswith("THINK structure: entered a fortress?")
    # the sentinel's alarms never reached the executive's own path (no pause-and-advisory for them)
    owned_replans = [e.reason for e in of(r, ReplanForced) if e.reason.startswith("alarm ") and any(k in e.reason for k in ("lava", "ghast", "piglin", "low_health", "falling", "on_fire"))]
    assert owned_replans == []
    s = ex.sentinel.summary()
    assert s["update"]["p99_ms"] < 5.0

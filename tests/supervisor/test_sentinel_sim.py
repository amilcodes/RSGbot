"""The danger sentinel on SimBody (real physics, real reflex skills, the executive's frame-rate
monitor): the player walks off a 16-block ledge holding a water bucket, in the pause tier.

* sentinel ON: the fall onset releases the walk, ``reflex.water_bucket_save`` clutches, the
  world is frozen and the planner gets one DANGER line: the player lands unhurt;
* sentinel OFF (the existing path): the fall alarm pauses and offers no clutch (the pause
  tier's timing-window denylist), so the same fall costs 13 HP.

That pair is the sim A/B for the decision record (docs/DECISIONS.md, "Danger sentinel")."""

import asyncio

from rsg.bodies.sim import SimHarness
from rsg.bodies.sim.testkit import fill, flat_world, give, place_player, run_until
from rsg.core.body import KeyState
from rsg.core.bodylock import Priority
from rsg.core.events import ReplanForced
from rsg.core.outcome import Issuer, Outcome, OutcomeStatus
from rsg.core.ruleset import TimingTier
from rsg.motor import register as register_motor
from rsg.supervisor import ExecutiveConfig, SupervisorConfig
from rsg.supervisor.sentinel import SentinelConfig
from rsg.supervisor.sentinel.events import SentinelResponded
from rsg.supervisor.testing import ScriptedSkill, evidence, make_spec, wire_executive

LEDGE_Y = 86  # floor at 70: a 16-block drop


def ledge_world():
    w = flat_world(seed=11, clear=30, half=20)
    fill(w, -2, LEDGE_Y - 1, -2, 2, LEDGE_Y - 1, 1, "minecraft:stone")  # a platform ending at z = 2
    place_player(w, 0.5, float(LEDGE_Y), 0.5, yaw=0.0)  # yaw 0 faces +z (south): straight off the edge
    give(w, ("minecraft:water_bucket", 1), ("minecraft:cobblestone", 16))
    return w


def walk_off_skill(h, holder):
    """Walks forward one tick at a time; after every tick the executive's frame-rate monitor sees a
    fresh capture (``monitor_once``: deterministic tick-rate frames, independent of wall-clock
    scheduling). A preempted lease ends the walk at its next body call."""

    async def run(ctx):
        await ctx.body.set_keys(KeyState(forward=True))
        for _ in range(200):
            await ctx.body.wait_ticks(1)
            await holder["ex"].monitor_once(await h.views.refresh())
            await asyncio.sleep(0)
        return Outcome.succeeded(ctx.call, [evidence(summary="walked")])

    return ScriptedSkill(make_spec("test.walk_off"), run)


async def stack(h, *, sentinel: bool):
    from rsg.knowledge.facts import load_fact_base

    cfg = SupervisorConfig(executive=ExecutiveConfig(idle_sleep_s=0.0, view_timeout_s=0.0, monitor_poll_s=0.002), sentinel=SentinelConfig(enabled=sentinel))
    holder: dict = {}
    sup, ex, reg = wire_executive(
        walk_off_skill(h, holder),
        ruleset=h.ruleset,
        clock=h.clock,
        pause=h.pause,
        lock=h.lock,
        views=h.views,
        bus=h.bus,
        predicates=h.predicates,
        inventory=h.inventory,
        coords=h.coords,
        capabilities=h.body.capabilities,
        milestones=h.milestones,
        key=h.supervisor_key,
        config=cfg,
        facts=load_fact_base(),
    )
    register_motor(reg)
    holder["ex"] = ex
    ex.context_extras.update(h.profile_extras())
    h.views.phase = sup.phase_for_views
    await h.views.refresh()
    return ex, reg


async def walk_off(h, ex, reg):
    call = reg.make_call("test.walk_off", {}, issued_by=Issuer.ARBITER, stage_epoch=0)
    out, _ = await asyncio.wait_for(ex._execute(call, Priority.SKILL, h.views.latest(), None), 30)
    if ex.sentinel is not None and ex.sentinel._task is not None:
        await asyncio.wait_for(ex.sentinel._task, 30)
    return out


async def test_sentinel_on_the_fall_is_clutched_and_the_planner_gets_one_line():
    h = await SimHarness.create(ledge_world(), tier=TimingTier.PAUSE, inventory_mode="truth")
    ex, reg = await stack(h, sentinel=True)
    out = await walk_off(h, ex, reg)
    w = h.world
    assert out.status is OutcomeStatus.CANCELLED  # the walk was released at the fall onset
    resp = [e for e in h.sink.events if isinstance(e, SentinelResponded)]
    assert [r.threats for r in resp] == [["fall"]], [r.note for r in resp]
    assert resp[0].aids[0]["skill"] == "reflex.water_bucket_save" and resp[0].aids[0]["status"] == "succeeded", resp[0].aids
    assert resp[0].froze and h.clock.paused
    assert resp[0].note.startswith("DANGER fall: falling") and "aid water_bucket_save ok" in resp[0].note
    assert [e.reason for e in h.sink.events if isinstance(e, ReplanForced)] == [resp[0].note]
    await h.pause.resume()
    run_until(w, lambda: w.player.on_ground, 100)
    assert w.player.health == 20 and w.player.y == 70.0  # ground truth: landed unhurt


async def test_sentinel_off_the_same_fall_hurts():
    h = await SimHarness.create(ledge_world(), tier=TimingTier.PAUSE, inventory_mode="truth")
    ex, reg = await stack(h, sentinel=False)
    out = await walk_off(h, ex, reg)
    w = h.world
    assert ex.sentinel is None and out.status is OutcomeStatus.CANCELLED  # the fall alarm paused and cancelled it
    assert not [a for a in ex.supervisor.actions.pending() if a.skill == "reflex.water_bucket_save"]  # denylisted in the pause tier
    if h.clock.paused:
        await h.pause.resume()  # the next decision resumes the world
    run_until(w, lambda: w.player.on_ground, 200)
    assert w.player.y == 70.0 and w.player.health <= 7  # 16 blocks: 13 damage

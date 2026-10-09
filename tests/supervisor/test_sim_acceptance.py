"""M16 acceptance tests driven by SimBody time advancement.

* the dusk deadline fires at day time 12,523 and the sleep-or-seal fallback runs;
* the iron deadline at minute 8 and the kit deadline at minute 12 force a re-plan;
* the three stall levels; loop detection while moving;
* death recovery versus an unrecoverable lava death;
* milestones refused on SIM evidence in a ruleset-mode stack.

The skills here are test stand-ins (M12-M15 own the real ones): they act through the
SimBody (``wait_ticks``) or, for the shelter, through the simulator's test kit, and report
SIM evidence, which OFFLINE_SIM accepts and a ruleset run never does.
"""

import asyncio
import math

import pytest
from pydantic import BaseModel

from rsg.bodies.sim import SimHarness
from rsg.bodies.sim import testkit as tk
from rsg.core.events import DeadlineExpired, FallbackTriggered, LoopDetected, MilestoneReached, SkillFinished, SkillStarted, StallDetected
from rsg.core.knowledge import PhaseId
from rsg.core.outcome import Outcome
from rsg.core.provenance import Provenance
from rsg.core.records import AttemptOutcome
from rsg.core.ruleset import RunMode
from rsg.core.skill import SkillSpec
from rsg.core.strategist import StrategistTrigger
from rsg.core.units import Dimension
from rsg.gates.options import StaticPhaseGuide
from rsg.supervisor import ExecutiveConfig, SupervisorConfig
from rsg.supervisor.events import DeathAttributed, MilestoneRefused, RespawnClicked
from rsg.supervisor.testing import ScriptedSkill, evidence, make_spec, make_supervisor, sup_view, wire_executive


def of(h, cls):
    return [e for e in h.sink.events if isinstance(e, cls)]


def started(h):
    return [e.skill for e in of(h, SkillStarted)]


def wait_skill(name, ticks, *, give=None):
    """Spends ``ticks`` of game time through the body; optionally hands the player items (progress)."""

    async def run(ctx):
        await ctx.body.wait_ticks(ticks)
        if give is not None:
            give()
        return Outcome.succeeded(ctx.call, [evidence(Provenance.SIM, f"{name} waited {ticks} ticks")])

    return ScriptedSkill(make_spec(name), run)


async def sim_stack(h, *skills, routes=None, phases=None, **kw):
    cfg = SupervisorConfig(executive=ExecutiveConfig(idle_sleep_s=0.0, view_timeout_s=0.0, monitor_poll_s=0.002))
    sup, ex, reg = wire_executive(
        *skills,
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
        config=kw.pop("config", cfg),
        guide=StaticPhaseGuide(phases or {}, routes or {}),
        **kw,
    )
    h.views.phase = sup.phase_for_views
    await h.views.refresh()
    return sup, ex


# --- dusk -----------------------------------------------------------------------------------------------------------


def seal_in_skill(h):
    """Test stand-in for survival.sleep_or_seal_in: two-thick cobblestone shell around the player."""

    async def run(ctx):
        p = h.world.player
        x, y, z = math.floor(p.x), math.floor(p.y), math.floor(p.z)
        tk.fill(h.world, x - 2, y - 1, z - 2, x + 2, y + 3, z + 2, "minecraft:cobblestone")
        tk.fill(h.world, x, y, z, x, y + 1, z, "minecraft:air")
        await ctx.body.wait_ticks(20)
        return Outcome.succeeded(ctx.call, [evidence(Provenance.SIM, "sealed in (sim)")])

    return ScriptedSkill(make_spec("survival.sleep_or_seal_in"), run)


async def test_dusk_deadline_fires_at_12523_and_sleep_or_seal_runs():
    # the scenario kit holds a stone pickaxe; inventory_mode "truth" verifies it (past the early-game hold)
    h = await SimHarness.create("dusk_on_surface", seed=2, monster_near=False, inventory_mode="truth")
    sup, ex = await sim_stack(
        h,
        wait_skill("overworld.look_around", 40),
        seal_in_skill(h),
        phases={"overworld_kit": ["overworld.look_around"]},
    )
    start_day = h.views.latest().clock.day_time_ticks
    assert start_day < 12_523
    for _ in range(80):
        await ex.step()
        if "survival.sleep_or_seal_in" in started(h):
            break
    dusk = [e for e in of(h, DeadlineExpired) if e.deadline_id == "ow.dusk"]
    assert len(dusk) == 1 and dusk[0].threshold == 12_523
    fb = next(e for e in of(h, FallbackTriggered) if e.fallback_id == "ow.sleep_or_seal_in")
    assert fb.deadline_id == "ow.dusk"
    # the scenario's IGT started at its day time, so the expiry stamp is the day time at the fire
    # (at most one 40-tick skill after the threshold)
    assert 12_523 <= dusk[0].stamp.tick < 12_523 + 40 + sup.config.clock.tick_interval_ticks
    assert "survival.sleep_or_seal_in" in started(h)
    fin = [e for e in of(h, SkillFinished) if e.skill == "survival.sleep_or_seal_in"]
    assert fin and fin[0].status == "succeeded"
    assert h.success()  # ground truth: alive and enclosed


async def test_dusk_deadline_timing_is_exact_to_the_supervisor_tick():
    h = await SimHarness.create("dusk_on_surface", seed=5, monster_near=False, day_time=12_400, inventory_mode="truth")
    sup, ex = await sim_stack(h, wait_skill("overworld.look_around", 10), seal_in_skill(h), phases={"overworld_kit": ["overworld.look_around"]})
    fired_at = None
    for _ in range(100):
        v = h.views.latest()
        await ex.step()
        if fired_at is None and [e for e in of(h, DeadlineExpired) if e.deadline_id == "ow.dusk"]:
            fired_at = v.clock.day_time_ticks
            break
    assert fired_at is not None
    assert 12_523 <= fired_at < 12_523 + sup.config.clock.tick_interval_ticks + 10


# --- overworld deadlines -----------------------------------------------------------------------------------------


class StaircaseParams(BaseModel):
    target_y_min: int
    target_y_max: int


def staircase_skill():
    async def run(ctx):
        await ctx.body.wait_ticks(200)
        return Outcome.succeeded(ctx.call, [evidence(Provenance.SIM, f"staircase to {ctx.call.params}")])

    return ScriptedSkill(make_spec("overworld.staircase_down", params_model=StaircaseParams), run)


async def test_iron_deadline_at_minute_8_and_kit_deadline_at_minute_12_force_replans():
    h = await SimHarness.create("fresh_spawn", seed=3, inventory_mode="truth")
    tk.give(h.world, ("minecraft:stone_pickaxe", 1))  # past the early-game hold, and the staircase can run
    replans: list[tuple[StrategistTrigger, str]] = []
    n = {"logs": 0}

    def progress():  # keeps the anti-stall quiet: one more log per minute of play
        n["logs"] += 1
        tk.give(h.world, ("minecraft:oak_log", 1))

    staircase = staircase_skill()
    sup, ex = await sim_stack(
        h,
        wait_skill("overworld.chop", 1200, give=progress),
        staircase,
        seal_in_skill(h),  # dusk falls at 10.4 minutes: without the seal-in the night kills the player
        phases={"overworld_kit": ["overworld.chop"]},
        request_replan=lambda trig, note: replans.append((trig, note)),
    )
    for _ in range(40):
        await ex.step()
        if any(e.deadline_id == "ow.kit_deadline" for e in of(h, DeadlineExpired)):
            break
    expired = {e.deadline_id: e for e in of(h, DeadlineExpired)}
    assert "ow.iron_deadline" in expired and "ow.kit_deadline" in expired
    iron_tick = expired["ow.iron_deadline"].stamp.tick
    kit_tick = expired["ow.kit_deadline"].stamp.tick
    assert 8 * 1200 <= iron_tick < 8 * 1200 + 1300
    assert 12 * 1200 <= kit_tick < 12 * 1200 + 1300
    # iron: the scripted staircase fallback ran with its params; kit: a forced re-plan
    stair = [e for e in of(h, SkillStarted) if e.skill == "overworld.staircase_down"]
    assert stair and stair[0].params == {"target_y_min": 40, "target_y_max": 50}   # the coded arbiter picks the forced option itself
    assert any(t is StrategistTrigger.DEADLINE_EXPIRED and "core.forced_replan" in note for t, note in replans)
    assert sup.terminal is None and n["logs"] >= 12


# --- stall ---------------------------------------------------------------------------------------------------------


async def test_three_stall_levels_on_simbody_then_stalled():
    h = await SimHarness.create("fresh_spawn", seed=4, inventory_mode="truth")
    sup, ex = await sim_stack(h, wait_skill("overworld.wander", 600), phases={"overworld_kit": ["overworld.wander"]})
    res = await ex.run(max_steps=200, monitor=False)
    levels = [e.level for e in of(h, StallDetected)]
    assert levels[:3] == [1, 2, 3]
    assert res.outcome is AttemptOutcome.STALLED
    assert "ow.go_structureless" in [e.fallback_id for e in of(h, FallbackTriggered)]
    assert "core.route_change" in [e.fallback_id for e in of(h, FallbackTriggered)]


async def test_position_loop_cancels_a_movement_skill_that_goes_nowhere():
    h = await SimHarness.create("fresh_spawn", seed=6)

    async def stuck(ctx):
        while True:
            await ctx.body.wait_ticks(20)
            await asyncio.sleep(0)

    spec = SkillSpec(name="overworld.travel_to", summary="travel", default_tick_budget=4000, max_tick_budget=8000)
    mover = ScriptedSkill(spec, stuck)
    sup, ex = await sim_stack(h, mover, phases={"overworld_kit": ["overworld.travel_to"]})
    await asyncio.wait_for(ex.run(max_steps=1), 30)
    loops = of(h, LoopDetected)
    assert loops and loops[0].skill == "overworld.travel_to" and "moved" in loops[0].detail
    fin = [e for e in of(h, SkillFinished) if e.skill == "overworld.travel_to"]
    assert fin[0].status == "cancelled" and fin[0].reason == "supervisor.loop"


# --- deaths ---------------------------------------------------------------------------------------------------------


async def test_death_recovery_after_a_recoverable_nether_death():
    h = await SimHarness.create("death_in_nether_items", seed=1)
    recovery = wait_skill("survival.death_recovery", 20)
    sup, ex = await sim_stack(h, recovery, start_phase=PhaseId.PEARLS)
    for _ in range(20):
        await ex.step()
        if "survival.death_recovery" in started(h):
            break
    assert of(h, RespawnClicked) and of(h, RespawnClicked)[0].ok
    att = of(h, DeathAttributed)[-1]
    assert att.cause == "mob" and att.recoverable and att.action == "death_recovery" and att.phase == "pearls"
    assert "survival.death_recovery" in started(h)
    assert h.world.player.alive


async def test_lava_death_is_not_chased_and_replans():
    h = await SimHarness.create("death_in_lava", seed=1)
    recovery = wait_skill("survival.death_recovery", 20)
    replans = []
    sup, ex = await sim_stack(h, recovery, wait_skill("overworld.look_around", 20), start_phase=PhaseId.PEARLS, request_replan=lambda t, n: replans.append((t, n)))
    for _ in range(12):
        await ex.step()
    att = of(h, DeathAttributed)[-1]
    assert att.cause == "lava" and att.recoverable is False and att.action == "replan"
    assert "survival.death_recovery" not in started(h)
    assert any(t is StrategistTrigger.DEATH for t, _ in replans)
    rec = sup.death_records()[0]
    assert rec.cause == "lava" and rec.recoverable is False and rec.recovered is False


# --- evidence rules -----------------------------------------------------------------------------------------------


async def test_milestones_refused_on_sim_evidence_in_a_ruleset_mode_stack():
    h = await SimHarness.create("fresh_spawn", seed=1)
    cast = ScriptedSkill(make_spec("portal.cast", milestones=["portal.lit"]))
    out = await h.run_skill(cast, {})
    assert out.status.value == "succeeded" and out.credited_in(RunMode.OFFLINE_SIM)
    assert all(e.provenance is Provenance.SIM for e in out.evidence)
    # the same outcome handed to a ruleset-mode supervisor is never credited
    sup, _bus, sink = make_supervisor(mode=RunMode.RULESET_PAUSE, start_phase=PhaseId.PORTAL)
    view = sup_view(0, mode=RunMode.RULESET_PAUSE, provenance=Provenance.PIXEL_HUD)
    credited = sup.on_outcome(cast.runs[-1].call, out, view, spec=cast.spec)
    assert credited == []
    assert [e.milestone_id for e in sink.events if isinstance(e, MilestoneRefused)] == ["portal.lit"]
    assert not sup.milestones.reached("portal.lit")
    # while the offline stack credits it
    sup_off, _b, sink_off = make_supervisor(start_phase=PhaseId.PORTAL)
    assert sup_off.on_outcome(cast.runs[-1].call, out, sup_view(0), spec=cast.spec) == ["portal.lit"]
    assert [e.milestone_id for e in sink_off.events if isinstance(e, MilestoneReached)] == ["portal.lit"]


async def test_sim_views_cannot_enter_a_ruleset_world_view():
    from rsg.core.errors import PrivilegedChannelForbidden

    h = await SimHarness.create("fresh_spawn", seed=1)
    v = h.views.latest()
    with pytest.raises(PrivilegedChannelForbidden):
        v.evolve(mode=RunMode.RULESET_PAUSE)
    assert v.dimension.value is Dimension.OVERWORLD

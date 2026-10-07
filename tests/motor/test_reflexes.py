"""The alarm reflexes: table coverage, behaviour on SimBody, and REFLEX-lease preemption."""

import asyncio

from rsg.bodies.sim.entities import AreaCloud
from rsg.bodies.sim.testkit import fill, flat_world, give, place_player, set_block
from rsg.core.body import KeyState
from rsg.core.bodylock import Priority
from rsg.core.catalogs import load_alarms
from rsg.core.outcome import Issuer, OutcomeStatus, SkillCall
from rsg.core.ruleset import TimingTier
from rsg.core.skill import SkillRegistry, run_skill_call
from rsg.core.units import Dimension
from rsg.motor import ALARM_REFLEXES, REFLEX_NAMES, get_reflex, reflex_for_alarm, register
from rsg.motor.skills import MOTOR_SKILLS

REQUIRED = {
    "reflex.retreat_and_eat",
    "reflex.creeper_evade",
    "reflex.break_line_of_sight",
    "reflex.lava_ledge_guard",
    "reflex.extinguish",
    "reflex.water_bucket_save",
    "reflex.breath_avoidance",
    "reflex.enderman_water_or_roof",
}


def test_every_alarm_reflex_is_registered():
    assert set(REFLEX_NAMES) == REQUIRED
    for alarm in load_alarms().alarms:
        assert ALARM_REFLEXES[alarm.id] in REFLEX_NAMES
    reg = SkillRegistry()
    names = register(reg)
    assert REQUIRED <= set(names) and all(n in reg for n in REQUIRED)
    for n in REQUIRED:
        spec = reg.get(n).spec
        assert spec.realtime_safe_idle and spec.max_tick_budget <= 600


def test_alarm_actions_differ_by_tier():
    assert reflex_for_alarm("alarm.creeper_hiss", TimingTier.PAUSE) == "pause"
    assert reflex_for_alarm("alarm.creeper_hiss", TimingTier.REALTIME) == "reflex.creeper_evade"
    assert reflex_for_alarm("alarm.falling") == "reflex.water_bucket_save"


async def _run(rig, w, name, *, tier=TimingTier.REALTIME, budget=None):
    r = await rig(w, tier=tier)
    reflex = get_reflex(name)
    call = SkillCall(skill=name, tick_budget=budget or reflex.spec.default_tick_budget, issued_by=Issuer.REFLEX, stage_epoch=0)
    ctx, lease = await r.h.context(call, Priority.REFLEX)
    out = await run_skill_call(reflex, ctx)
    return r, out


async def test_creeper_evade_reaches_the_cancel_distance(rig):
    w = flat_world(seed=1, half=30, clear=12)
    w.spawn_mob("creeper", w.player.dim, (0.5, 70.0, 3.5))
    r, out = await _run(rig, w, "reflex.creeper_evade")
    assert out.status is OutcomeStatus.SUCCEEDED, out
    c = next(m for m in w.mobs("creeper"))
    p = w.player
    assert ((c.x - p.x) ** 2 + (c.z - p.z) ** 2) ** 0.5 >= 7.0
    assert p.health == 20 and p.alive


async def test_creeper_evade_without_a_threat(rig):
    r, out = await _run(rig, flat_world(seed=1), "reflex.creeper_evade")
    assert out.status is OutcomeStatus.FAILED and out.reason == "reflex.no_threat"


async def test_creeper_evade_hears_the_pixel_form_hiss(rig):
    """Pixel perception emits the stem key ('entity.creeper.primed'), the reflex asks for the
    language key ('subtitles.entity.creeper.primed'): the lookup matches both forms."""
    from rsg.core.observation import Subtitle
    from rsg.motor.reflexes.skills import CREEPER_HISS

    assert CREEPER_HISS.startswith("subtitles.")
    stem = CREEPER_HISS[len("subtitles.") :]
    assert Subtitle(text="x", key=stem).matches_key(CREEPER_HISS) and Subtitle(text="x", key=CREEPER_HISS).matches_key(stem)
    w = flat_world(seed=1, half=30, clear=12)
    p = w.player
    src = (p.x, p.y, p.z - 3.0)
    w.play_sound(stem, p.dim, src)  # an unseen creeper's hiss, as the pixel reader names it
    r, out = await _run(rig, w, "reflex.creeper_evade")
    # without the both-forms lookup this is FAILED reflex.no_threat (no creeper seen, no hiss matched)
    assert out.status is OutcomeStatus.UNVERIFIED, out
    assert "unseen creeper" in (out.detail or "")
    assert ((w.player.x - src[0]) ** 2 + (w.player.z - src[2]) ** 2) ** 0.5 > 3.0


async def test_lava_ledge_guard_steps_away(rig):
    w = flat_world(seed=2)
    fill(w, -2, 69, 2, 2, 69, 3, "minecraft:lava")
    place_player(w, 0.5, 70, 0.6, yaw=0.0, pitch=30.0)
    r, out = await _run(rig, w, "reflex.lava_ledge_guard")
    assert out.status is OutcomeStatus.SUCCEEDED, out
    assert w.player.z < -0.5 and w.player.fire_ticks == 0


async def test_extinguish_with_water_at_the_feet(rig):
    w = flat_world(seed=3)
    give(w, ("minecraft:water_bucket", 1))
    w.player.fire_ticks = 200
    r, out = await _run(rig, w, "reflex.extinguish")
    assert out.status is OutcomeStatus.SUCCEEDED, out
    assert w.player.fire_ticks == 0
    assert w.player.inventory.count("minecraft:water_bucket") == 1  # picked back up


async def test_extinguish_in_the_nether_drinks_fire_resistance(rig):
    w = flat_world(seed=3, dim=Dimension.NETHER, floor="minecraft:netherrack")
    give(w, ("minecraft:potion", 1, "fire_resistance"))
    w.player.fire_ticks = 200
    r, out = await _run(rig, w, "reflex.extinguish")
    assert out.status is OutcomeStatus.SUCCEEDED, out
    assert "fire_resistance" in w.player.effects


async def test_water_bucket_save_lands_without_damage(rig):
    w = flat_world(seed=4, clear=40)
    give(w, ("minecraft:water_bucket", 1))
    place_player(w, 0.5, 92.0, 0.5)
    w.player.on_ground = False
    r, out = await _run(rig, w, "reflex.water_bucket_save", budget=200)
    assert out.status is OutcomeStatus.SUCCEEDED, out
    assert w.player.health == 20 and w.player.y == 70.0


async def test_water_bucket_save_in_the_nether_is_unavailable_by_physics(rig):
    w = flat_world(seed=4, dim=Dimension.NETHER, floor="minecraft:netherrack")
    give(w, ("minecraft:water_bucket", 1))
    r, out = await _run(rig, w, "reflex.water_bucket_save")
    assert out.status is OutcomeStatus.FAILED and out.reason == "reflex.water_evaporates"


async def test_breath_avoidance_leaves_the_cloud(rig):
    w = flat_world(seed=5, dim=Dimension.END, floor="minecraft:end_stone")
    place_player(w, 0.5, 70, 0.5, yaw=0.0, pitch=30.0)
    w.spawn(AreaCloud(w.player.dim, 0.5, 70.0, 2.0, 3.0, 400, 6.0))
    r, out = await _run(rig, w, "reflex.breath_avoidance")
    assert out.status is OutcomeStatus.SUCCEEDED, out
    assert ((w.player.x - 0.5) ** 2 + (w.player.z - 2.0) ** 2) ** 0.5 > 4.0


async def test_breath_avoidance_swims_up_for_air(rig):
    w = flat_world(seed=5, clear=12)
    fill(w, -3, 70, -3, 3, 74, 3, "minecraft:water")
    w.player.air = 60
    r, out = await _run(rig, w, "reflex.breath_avoidance", budget=300)
    assert out.status is OutcomeStatus.SUCCEEDED, out


async def test_enderman_water_or_roof(rig):
    w = flat_world(seed=6)
    give(w, ("minecraft:water_bucket", 1))
    r, out = await _run(rig, w, "reflex.enderman_water_or_roof")
    assert out.status is OutcomeStatus.SUCCEEDED, out
    assert w.block_name(w.player.dim, 0, 70, 0) == "minecraft:water"
    w2 = flat_world(seed=6, dim=Dimension.NETHER, floor="minecraft:netherrack")
    give(w2, ("minecraft:netherrack", 4))
    set_block(w2, 0, 73, 0, "minecraft:netherrack")
    r2, out2 = await _run(rig, w2, "reflex.enderman_water_or_roof")
    assert out2.status is OutcomeStatus.SUCCEEDED, out2
    assert w2.block_name(w2.player.dim, 0, 72, 0) == "minecraft:netherrack"


async def test_retreat_and_eat(rig):
    w = flat_world(seed=7, half=30)
    give(w, ("minecraft:bread", 3))
    w.player.hunger = 10
    w.spawn_mob("zombie", w.player.dim, (0.5, 70.0, 4.5))
    r, out = await _run(rig, w, "reflex.retreat_and_eat", budget=400)
    assert out.status is OutcomeStatus.SUCCEEDED, out
    assert w.player.hunger > 10


async def test_break_line_of_sight_walls_off_a_blaze(rig):
    w = flat_world(seed=8, dim=Dimension.NETHER, floor="minecraft:netherrack")
    give(w, ("minecraft:cobblestone", 8))
    w.spawn_mob("blaze", w.player.dim, (0.5, 70.0, 9.5))
    r, out = await _run(rig, w, "reflex.break_line_of_sight", budget=400)
    assert out.status is OutcomeStatus.SUCCEEDED, out
    assert [w.block_name(w.player.dim, 0, y, 1) for y in (70, 71)] == ["minecraft:cobblestone"] * 2  # a 2-high wall toward it
    assert w.player.health == 20


async def test_a_reflex_preempts_a_running_skill_and_keys_are_released(rig):
    w = flat_world(seed=9, half=40)
    r = await rig(w, tier=TimingTier.REALTIME)
    walk = next(s for s in MOTOR_SKILLS if s.spec.name == "motor.walk_to")
    call = SkillCall(skill="motor.walk_to", params={"x": 35.5, "z": 35.5, "tol": 0.35}, tick_budget=5000, issued_by=Issuer.TEST, stage_epoch=0)
    r.lease.release()
    ctx, lease = await r.h.context(call, Priority.SKILL)
    task = asyncio.create_task(run_skill_call(walk, ctx, poll_interval_s=0.001))
    await asyncio.sleep(0.01)
    reflex_lease = await r.h.lock.acquire("reflex:test", Priority.REFLEX)
    out = await task
    assert out.status is OutcomeStatus.CANCELLED and out.reason == "core.preempted"
    assert w.player.keys == KeyState()  # the preemption released every key
    assert reflex_lease.active
    reflex_lease.release()


async def test_reflex_safe_idle_sneaks(rig):
    r = await rig(flat_world(seed=10))
    reflex = get_reflex("reflex.creeper_evade")
    await reflex.safe_idle(r.ctx)
    await r.ctx.body.wait_ticks(1)
    assert r.player.keys.sneak and not r.player.keys.forward

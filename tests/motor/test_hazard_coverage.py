"""The motor on a VIEW-LIMITED hazard reading (the pixel body without learned weights).

The SimBody's hazard channel is rewritten into what the classical detector gives a PixelBody:
completeness confidence 0.5 (below every floor), lava / fire / magma only where the current
frustum shows them (no drops, ever), and a :class:`HazardCoverage` of that frustum minus the
HUD strip, the F3 band and the hands. The motor must then

* sneak only near seen or unverifiable lava / edges (not on every chunk, as on the live run);
* place a flammable block only once every column within reach was SEEN clear (it looks around),
  and refuse it when the look-around finds lava behind the player;
* never treat behind the player as clear (no survey: refused);
* report a break's lava exposure from the opened cell being in view.
"""

from __future__ import annotations

import math

import numpy as np
import pytest

from rsg.bodies.sim.testkit import fill, flat_world, give, set_block
from rsg.core.observation import HazardKind, HazardObservation, ObsChannel, Reading, ReadingStatus
from rsg.core.units import BlockPos, Facing, Vec3
from rsg.motor import BlockFace, Face, MotorConfig
from rsg.motor.hazards import columns_within, lava_check, memory
from rsg.motor.sense import Snapshot
from rsg.perception.detector.camera import CameraModel
from rsg.perception.vision.coverage import HazardCoverage, HazardScan

W, H = 1280, 720
CAM = CameraModel(W, H, 70.0)
# the PixelBody's overlay rects (F3 band on top, HUD strip) and the detector's hand rects
KEEP = np.full((H, W), 255, np.uint8)
KEEP[: int(0.3 * H), :] = 0
KEEP[int(0.9 * H) :, int(0.35 * W) : int(0.65 * W)] = 0
KEEP[int(0.58 * H) :, int(0.62 * W) :] = 0
KEEP[int(0.58 * H) :, : int(0.38 * W)] = 0
CLASSICAL = (HazardKind.LAVA, HazardKind.FIRE, HazardKind.MAGMA)


def view_limited(rig, *, coverage_conf: float = 0.85):
    """Rewrite every capture's HAZARDS reading into a classical, view-limited one."""
    body = rig.mc.body
    original = body.capture
    stats = {"captures": 0}

    async def capture():
        obs = await original()
        stats["captures"] += 1
        r = obs.get(ObsChannel.HAZARDS)
        f3 = obs.f3.value_or_none()
        if not r.known or f3 is None or f3.facing is None or f3.xyz is None:
            return obs
        cov = HazardCoverage.from_keep(CAM, KEEP, kinds=CLASSICAL, confidence=coverage_conf)
        eye = Vec3(f3.xyz.x, f3.xyz.y + rig.mc.facts.eye_height_for(rig.mc.sneak_held), f3.xyz.z)
        seen: list[HazardObservation] = []
        for h in r.value:
            if h.kind not in CLASSICAL or h.position is None:
                continue  # the colour cues never see drops
            p = h.position
            if cov.sees_many(eye, f3.facing, np.array([[math.floor(p.x) + 0.5, math.floor(f3.xyz.y + 1e-3), math.floor(p.z) + 0.5]]))[0] or cov.sees(eye, f3.facing, p):
                seen.append(h)
        cov = HazardCoverage.from_keep(
            CAM, KEEP, kinds=CLASSICAL, confidence=coverage_conf,
            holes=[_bbox(eye, f3.facing, h.position) for h in seen],
        )
        new = Reading(value=HazardScan(seen, cov), status=ReadingStatus.OK, confidence=0.5, provenance=r.provenance, stamp=r.stamp, source="test.classical")
        return obs.model_copy(update={"readings": {**obs.readings, ObsChannel.HAZARDS: new}})

    body.capture = capture
    return stats


def _bbox(eye: Vec3, facing: Facing, p: Vec3) -> tuple[float, float, float, float]:
    """Screen box of the lava cell's top face (a reported region is a hole in the coverage)."""
    x, z, y = math.floor(p.x), math.floor(p.z), math.floor(p.y) + 0.9
    pts = [CAM.project_point(eye, facing, Vec3(x + dx, y, z + dz)) for dx in (0, 1) for dz in (0, 1)]
    pts = [q for q in pts if q is not None]
    if not pts:
        return (0.0, 0.0, 0.0, 0.0)
    us, vs = [q[0] for q in pts], [q[1] for q in pts]
    return (min(us), min(vs), max(us), max(vs))


def record_sneak(r):
    """The sneak state of every forward movement the walk sends (chunks through ``mc.move`` and
    the continuous gait's held keys through ``mc.set_keys``)."""
    seen: list[bool] = []
    original, original_set = r.mc.move, r.mc.set_keys

    async def move(keys, ticks):
        if keys.forward:
            seen.append(keys.sneak)
        return await original(keys, ticks)

    async def set_keys(keys):
        if keys.forward:
            seen.append(keys.sneak)
        return await original_set(keys)

    r.mc.move = move
    r.mc.set_keys = set_keys
    return seen


# --- sense --------------------------------------------------------------------------------------------------------


async def test_a_view_limited_reading_is_never_complete(rig):
    r = await rig(flat_world(seed=11))
    view_limited(r)
    s = await r.mc.snap(ObsChannel.F3, ObsChannel.HAZARDS)
    assert isinstance(s, Snapshot)
    assert not s.hazards_known  # never "no hazards around the player"
    assert s.hazard_coverage is not None and s.raw_hazard_coverage is s.hazard_coverage
    assert s.reading(ObsChannel.HAZARDS).known  # no capture retries: the reading itself is there
    low = Snapshot(s.obs, 0.9)  # a stricter floor than the coverage's in-view confidence
    assert low.hazard_coverage is None and low.raw_hazard_coverage is not None


async def test_behind_the_player_is_unverified_until_seen(rig):
    w = flat_world(seed=12)
    r = await rig(w)
    view_limited(r)
    await r.m.aim.look_to(Facing(0.0, 30.0), tol_deg=2.0)
    s = await r.mc.snap(ObsChannel.F3, ObsChannel.HAZARDS)
    feet = s.position
    chk = lava_check(r.mc, s, feet, 2.0)
    behind = {c for c in chk.unverified if c[1] < math.floor(feet.z)}
    assert behind and not chk.clear  # columns behind (z < feet) were never in view
    await r.m.aim.look_to(Facing(180.0, 55.0), tol_deg=3.0)
    s2 = await r.mc.snap(ObsChannel.F3, ObsChannel.HAZARDS)
    chk2 = lava_check(r.mc, s2, feet, 2.0)
    fx, fz = math.floor(feet.x), math.floor(feet.z)
    assert (fx, fz - 1) in behind and (fx, fz - 1) not in chk2.unverified  # directly behind: now seen
    assert len(set(chk2.unverified) & behind) < len(behind)
    ahead = {c for c in columns_within(feet, 2.0) if c[1] > fz} - set(chk.unverified)
    assert ahead and not (ahead & set(chk2.unverified))  # the memory keeps what the first view verified


# --- walking ---------------------------------------------------------------------------------------------------------


async def test_walk_no_longer_sneaks_every_chunk(rig):
    """Live 2026-10-06: with HAZARDS unknown every walk chunk sneaked and no step was ever jumped."""
    w = flat_world(seed=13)
    r = await rig(w)
    stats = view_limited(r)
    seen = record_sneak(r)
    res = await r.m.move.walk_to((0.5, 12.5))
    assert res.ok, res
    assert seen and not all(seen), seen  # unsneaked once the corridor and the floor were verified
    assert stats["captures"] > 0


async def test_walk_sneaks_over_floor_the_probe_has_not_confirmed(rig):
    """The colour cues cannot see drops: without an F3-confirmed floor under the next move, sneak."""
    w = flat_world(seed=23)
    r = await rig(w, config=MotorConfig(hazard_survey=False, walk_floor_glances=0))
    view_limited(r)
    await r.m.aim.look_to(Facing(0.0, 0.0), tol_deg=2.0)  # level: the probe hits nothing on the floor
    seen = record_sneak(r)
    s = await r.mc.snap(ObsChannel.F3, ObsChannel.HAZARDS)
    from rsg.motor.primitives.move import assess_hazards

    hz = assess_hazards(r.mc, s, s.position, 0.0, reach=0.6, path=1.0)
    assert hz.edge_unverified and hz.near_edge and not hz.hazards_known
    res = await r.m.move.walk_to((0.5, 3.5), pitch=0.0)  # the caller pins the camera level: the probe can never confirm the floor
    assert res.ok, res
    assert seen and all(seen), seen  # every move over unconfirmed floor sneaks
    # free to aim the probe, the walk looks at the next column from rest (no glance budget needed) and walks
    seen.clear()
    res = await r.m.move.walk_to((0.5, 8.5))
    assert res.ok, res
    assert seen and not seen[0], seen
    assert res.data["gait_metrics"]["probe_tracks"] >= 1 and res.data["gait_metrics"]["glances"] == 0


async def test_floor_glances_replace_sneaking_over_unprobed_floor(rig):
    """Micro-bench T1 2026-10-06: every live walk began with two or three blocks of sneaking
    (the walk pitch probes ~3 blocks ahead, never the next ones). A glance down the heading
    confirms them, and the first chunk walks."""
    w = flat_world(seed=23)
    r = await rig(w, config=MotorConfig(hazard_survey=False))
    view_limited(r)
    await r.m.aim.look_to(Facing(0.0, 0.0), tol_deg=2.0)
    seen = record_sneak(r)
    res = await r.m.move.walk_to((0.5, 8.5))
    assert res.ok, res
    assert seen and not seen[0], seen
    gm = res.data["gait_metrics"]
    assert gm["glances"] + gm["probe_tracks"] >= 1 and res.data["gait"].get("walk", 0) > res.data["gait"].get("sneak:floor_unverified", 0)
    assert res.data["gait_metrics"]["sneak_toggles"] == 0


async def test_walk_sneaks_beside_seen_lava_and_stops_before_lava_ahead(rig):
    w = flat_world(seed=14)
    set_block(w, -1, 69, 0, "minecraft:lava")  # beside the start, 1.5 blocks to the side
    r = await rig(w)
    view_limited(r)
    await r.m.aim.look_to(Facing(90.0, 50.0), tol_deg=2.0)  # yaw 90 faces -x: the lava is seen (and remembered)
    seen = record_sneak(r)
    res = await r.m.move.walk_to((0.5, 9.5))
    assert res.ok, res
    assert seen[0] and not all(seen), seen  # sneaks while the seen lava is within the margin, not after
    w2 = flat_world(seed=15)
    fill(w2, -2, 69, 5, 2, 69, 6, "minecraft:lava")
    r2 = await rig(w2)
    view_limited(r2)
    res2 = await r2.m.move.walk_to((0.5, 10.5))
    assert not res2.ok and res2.reason == "motor.lava_ahead", res2


# --- flammable placement ----------------------------------------------------------------------------------------------


async def test_flammable_placement_is_allowed_once_the_reach_is_seen_clear(rig):
    w = flat_world(seed=16)
    give(w, ("minecraft:oak_planks", 4))
    r = await rig(w)
    view_limited(r)
    turns = []
    original = r.mc.body.look

    async def look(dy, dp, mode):
        turns.append((dy, dp))
        return await original(dy, dp, mode)

    r.mc.body.look = look
    res = await r.m.blocks.place_on(BlockFace(BlockPos(0, 69, 2), Face.UP), "minecraft:oak_planks")
    assert res.ok, res  # live run: refused as motor.hazards_unreadable on every try
    assert w.block_name(w.player.dim, 0, 70, 2) == "minecraft:oak_planks"
    assert turns  # it looked around first (behind the player is never clear from one view)


async def test_flammable_placement_is_refused_when_the_look_around_finds_lava_behind(rig):
    w = flat_world(seed=17)
    give(w, ("minecraft:oak_planks", 4))
    set_block(w, 0, 69, -3, "minecraft:lava")  # behind the player, within reach
    r = await rig(w)
    view_limited(r)
    await r.m.aim.look_to(Facing(0.0, 30.0), tol_deg=2.0)  # facing away from it
    res = await r.m.blocks.place_on(BlockFace(BlockPos(0, 69, 2), Face.UP), "minecraft:oak_planks")
    assert not res.ok and res.reason == "motor.refused_flammable_near_lava", res
    assert w.block_name(w.player.dim, 0, 70, 2) == "minecraft:air"


async def test_unseen_columns_refuse_a_flammable_only_where_strict(rig):
    """Live S1 2026-10-08: requiring every column within reach to be seen blocked the crafting table on
    open plains in every attempt. Lava seen (or an unusable hazard reading) still refuses everywhere;
    columns nobody looked at refuse only in strict mode (the Nether / an unknown dimension)."""
    from rsg.motor.context import F3, MotorAbort
    from rsg.motor.primitives.blocks import HAZARDS, refuse_flammable_near_lava

    w = flat_world(seed=18)
    give(w, ("minecraft:oak_planks", 4))
    r = await rig(w, config=MotorConfig(hazard_survey=False))
    view_limited(r)
    snap = await r.mc.snap(F3, HAZARDS)
    with pytest.raises(MotorAbort) as e:
        refuse_flammable_near_lava(r.mc, snap, "minecraft:oak_planks", strict=True)
    assert e.value.result.reason == "motor.hazards_unreadable" and "not seen" in e.value.result.detail
    res = await r.m.blocks.place_on(BlockFace(BlockPos(0, 69, 2), Face.UP), "minecraft:oak_planks")
    assert res.ok, res  # the Overworld: behind is unseen, no lava was seen


async def test_low_in_view_confidence_is_unreadable(rig):
    w = flat_world(seed=19)
    give(w, ("minecraft:oak_planks", 4))
    r = await rig(w)
    view_limited(r, coverage_conf=0.5)  # e.g. uncalibrated colour models: below the 0.8 floor
    res = await r.m.blocks.place_on(BlockFace(BlockPos(0, 69, 2), Face.UP), "minecraft:oak_planks")
    assert not res.ok and res.reason == "motor.hazards_unreadable", res


# --- breaking ---------------------------------------------------------------------------------------------------------


async def test_break_lava_exposure_comes_from_the_opened_cell_in_view(rig):
    w = flat_world(seed=20)
    give(w, ("minecraft:stone_pickaxe", 1))
    set_block(w, 0, 70, 2, "minecraft:stone")
    r = await rig(w)
    view_limited(r)
    res = await r.m.blocks.break_target(BlockPos(0, 70, 2), tool="minecraft:stone_pickaxe")
    assert res.ok and res.data["lava_exposed"] is False, res  # was None (hazards_unreadable) on the live body


async def test_lava_seen_earlier_is_remembered(rig):
    w = flat_world(seed=21)
    set_block(w, 1, 69, 2, "minecraft:lava")
    r = await rig(w)
    view_limited(r)
    await r.m.aim.look_to(Facing(0.0, 45.0), tol_deg=2.0)
    await r.mc.snap(ObsChannel.F3, ObsChannel.HAZARDS)
    assert memory(r.mc).lava  # seen
    await r.m.aim.look_to(Facing(180.0, 30.0), tol_deg=2.0)  # now behind the camera
    s = await r.mc.snap(ObsChannel.F3, ObsChannel.HAZARDS)
    assert not s.hazard_items(HazardKind.LAVA)  # this view does not show it ...
    chk = lava_check(r.mc, s, s.position, 2.0)
    assert chk.lava  # ... but it is not forgotten


@pytest.mark.parametrize("dist", [3.5])
async def test_complete_readings_keep_the_old_meaning(rig, dist):
    """State / sim bodies (no coverage): unchanged behaviour, no looks."""
    w = flat_world(seed=22)
    give(w, ("minecraft:oak_planks", 4))
    r = await rig(w)
    turns = []
    original = r.mc.body.look

    async def look(dy, dp, mode):
        turns.append((dy, dp))
        return await original(dy, dp, mode)

    r.mc.body.look = look
    s = await r.mc.snap(ObsChannel.F3, ObsChannel.HAZARDS)
    assert s.hazards_known and s.hazard_coverage is None
    res = await r.m.blocks.place_on(BlockFace(BlockPos(0, 69, 2), Face.UP), "minecraft:oak_planks")
    assert res.ok, res
    assert all(abs(dy) < 90 for dy, _ in turns)  # only the aim, no look-around


# --- the floor probe through ground plants (micro-bench T1 2026-10-06) ---------------------------------------------------


def test_a_plant_at_the_feet_level_proves_the_floor_below_it():
    """In forests and plains the walking probe mostly hits grass / flowers at the feet level; the
    floor was never confirmed and every live walk sneaked (~1.1 blocks/s instead of 4.3)."""
    from types import SimpleNamespace as NS

    from rsg.core.stamp import Stamp
    from rsg.core.units import Vec3 as V
    from rsg.motor.hazards import HazardMemory, supported_floor_y

    assert supported_floor_y(64, "minecraft:grass") == 63 and supported_floor_y(64, "minecraft:snow") == 63
    assert supported_floor_y(63, "minecraft:grass_block") == 63 and supported_floor_y(64, "minecraft:oak_log") == 64

    def snap(tb, tid):
        f3 = NS(facing=Facing(0.0, 30.0), targeted_block=tb, targeted_block_id=tid)
        return NS(position=V(0.5, 64.0, 0.5), f3=f3, facing=f3.facing, stamp=Stamp(wall=1.0, tick=100), hazards_known=True,
                  hazard_coverage=None, raw_hazard_coverage=None, hazard_items=lambda *k: [])

    mc = NS(risk=NS(max_voluntary_drop_blocks=2), facts=NS(eye_height_for=lambda sneak: 1.62), sneak_held=False, config=NS(hazard_memory_radius=6.0))
    mem = HazardMemory()
    mem.observe(mc, snap(BlockPos(0, 64, 3), "minecraft:grass"))
    assert mem.floor_ok((0, 3), 64, 2, 100.0, 200.0)  # floor 63 under the grass plant
    mem.observe(mc, snap(BlockPos(0, 64, 4), "minecraft:oak_log"))
    assert not mem.floor_ok((0, 4), 64, 2, 100.0, 200.0)  # a solid block at the feet level is a wall, not a floor


def test_the_probe_ray_verifies_its_floor_column_free_of_lava():
    """Live W1 2026-10-06: 77 % of walk cycles sneaked for "lava unverified" columns while the
    overlays hid them from the hazard detector. A probe hit on walkable floor whose F3 fluid ray
    ended at the same block with no fluid proves that column lava-free at the walking level; an
    unread or different fluid target proves nothing, and a wall block at the feet level is no floor."""
    from types import SimpleNamespace as NS

    from rsg.core.stamp import Stamp
    from rsg.core.units import Vec3 as V
    from rsg.motor.hazards import LAVA_KINDS, HazardMemory

    def snap(tb, tid, fluid=None, fluid_id=None):
        f3 = NS(facing=Facing(0.0, 30.0), targeted_block=tb, targeted_block_id=tid, targeted_fluid=fluid, targeted_fluid_id=fluid_id)
        return NS(position=V(0.5, 64.0, 0.5), f3=f3, facing=f3.facing, stamp=Stamp(wall=1.0, tick=100), hazards_known=True,
                  hazard_coverage=None, raw_hazard_coverage=None, hazard_items=lambda *k: [])

    mc = NS(risk=NS(max_voluntary_drop_blocks=2), facts=NS(eye_height_for=lambda sneak: 1.62), sneak_held=False, config=NS(hazard_memory_radius=6.0, hazard_memory_ticks=200))
    mem = HazardMemory()
    mem.observe(mc, snap(BlockPos(0, 63, 3), "minecraft:grass_block", BlockPos(0, 63, 3), "minecraft:empty"))
    assert mem.verified((0, 3), 64, LAVA_KINDS, 100.0, 200.0)
    mem.observe(mc, snap(BlockPos(0, 63, 4), "minecraft:grass_block"))  # fluid line unread
    assert not mem.verified((0, 4), 64, LAVA_KINDS, 100.0, 200.0)
    mem.observe(mc, snap(BlockPos(0, 63, 5), "minecraft:stone", BlockPos(0, 64, 5), "minecraft:lava"))  # lava on the ray
    assert not mem.verified((0, 5), 64, LAVA_KINDS, 100.0, 200.0)
    mem.observe(mc, snap(BlockPos(1, 63, 2), "minecraft:stone", BlockPos(1, 64, 2), "minecraft:empty"))  # another block
    assert not mem.verified((1, 2), 64, LAVA_KINDS, 100.0, 200.0)
    mem.observe(mc, snap(BlockPos(0, 59, 6), "minecraft:stone", BlockPos(0, 59, 6), "minecraft:empty"))  # a drop, not floor
    assert not mem.verified((0, 6), 64, LAVA_KINDS, 100.0, 200.0)
    assert not mem.verified((0, 3), 64, LAVA_KINDS, 400.0, 200.0)  # the TTL still applies


# --- the motor fast path: a hazard reading from an earlier full frame ---------------------------------------------


async def test_a_fast_snapshot_uses_its_hazard_source_pose_and_folds_it_once(rig):
    """PixelBody.capture_motor merges the latest full read's HAZARDS under fresh F3 readings. The
    coverage is geometry of THAT frame's view: hazard_view must use the source's eye and facing, and
    the memory must fold the source once, at its own tick (not refresh it with every fast frame)."""
    from rsg.motor.hazards import hazard_view

    w = flat_world(seed=31)
    r = await rig(w)
    view_limited(r)
    await r.m.aim.look_to(Facing(0.0, 50.0), tol_deg=2.0)
    full = await r.mc.body.capture()  # the "slow" full read, facing +z
    await r.m.aim.look_to(Facing(180.0, 50.0), tol_deg=2.0)
    fresh = await r.mc.body.capture()  # a later frame: facing -z
    merged = fresh.model_copy(update={"readings": {**fresh.readings, ObsChannel.HAZARDS: full.get(ObsChannel.HAZARDS)}, "hazard_source": full})
    s_full, s_fast = Snapshot(full), Snapshot(merged)
    assert s_fast.hazard_source is not None and s_fast.hazard_source.obs is full
    v = hazard_view(r.mc, s_fast)
    assert v.facing == s_full.facing and v.facing != s_fast.facing
    mem = memory(r.mc)
    mem.clear.clear()
    mem.observe(r.mc, s_fast)
    t_full = float(full.stamp.tick)
    # the fast frame's own F3 floor probe (its fluid line ends empty on the floor top, as in the live
    # overlay) verifies its probe column at the fast tick; every other entry is the source's fold
    tb = s_fast.f3.targeted_block
    probe_key = (tb.x, math.floor(s_fast.position.y + 1e-3), tb.z) if tb is not None else None

    def folded() -> dict:
        return {k: v for k, v in mem.clear.items() if k != probe_key}

    assert folded() and all(t == t_full for t, _ in folded().values())
    keys = set(folded())
    later = merged.model_copy(update={"stamp": merged.stamp.model_copy(update={"tick": merged.stamp.tick + 40})})
    mem.observe(r.mc, Snapshot(later))  # the same slow read under a newer fast frame: not re-folded
    assert set(folded()) == keys and all(t == t_full for t, _ in folded().values())
    # the columns verified are the ones in FRONT of the full read's view (+z), none behind it
    pos = s_full.position
    assert all(z >= math.floor(pos.z) - 1 for (_, _, z) in keys)


async def test_the_flammable_look_around_returns_to_the_aim(rig):
    """The lava survey before using / placing a flammable block turns the camera; the use must still act where
    the caller aimed (live FULL 2026-10-09: "the facing jumped during use" and the crafting table went
    elsewhere). Minimal safety skips the survey altogether."""
    from rsg.motor.context import F3, MotorConfig
    from rsg.motor.geometry import angular_error
    from rsg.motor.primitives.blocks import HAZARDS, check_flammable_place

    for safety, surveyed in (("standard", True), ("minimal", False)):
        w = flat_world(seed=21)
        give(w, ("minecraft:crafting_table", 1))
        r = await rig(w, config=MotorConfig(safety=safety))
        view_limited(r)
        aim = Facing(37.0, 41.0)
        await r.m.aim.look_to(aim, tol_deg=0.5)
        turns_before = len(getattr(r.h, "look_log", []) or [])
        snap = await r.mc.snap(F3, HAZARDS)
        out = await check_flammable_place(r.mc, snap, "minecraft:crafting_table")
        assert out.facing is not None and max(map(abs, angular_error(out.facing, aim))) <= 0.6, (safety, out.facing)
        if not surveyed:
            assert len(getattr(r.h, "look_log", []) or []) == turns_before

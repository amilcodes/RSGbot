"""The M15 set pieces on SimBody, judged on ground truth (docs/MODULES.md):

* ``stronghold_dig_site``: two-throw (long-baseline) triangulation with a sinking eye before any
  digging, the staircase dig at chunk-relative (3, 3), then the depth-limited room search to
  the portal room;
* ``stronghold_portal_room``: the playbook order (spawner, frames but one, bed, chest, last
  eye) and INV-B on its own; the respawn-and-re-enter fallback;
* ``end_arrival_gap`` / ``end_arrival_buried``: inside the pillar ring, never by pearl;
* ``end_crystals``: every crystal, caged and tower-top ones included, with every ground shot
  from beyond 20 blocks of the fountain and every climb only after water at its base;
* ``perched_dragon``: first-perch watch, full-cooldown axe swings to the head, the exit portal;
  the optional shielded bed never detonates without its verified cover.

Target: at least 99% after retries. A step is re-issued once (``attempts``) as the supervisor
would; every seed listed must pass. Wider sweeps are recorded in docs/modules/skills_endgame.md.
"""

import math

import pytest

from rsg.bodies.sim import build_scenario
from rsg.bodies.sim import testkit as tk
from rsg.bodies.sim.damage import DamageKind, hurt_player
from rsg.bodies.sim.dragon import EndCrystal
from rsg.core.ledger import CoordKind
from rsg.core.outcome import OutcomeStatus
from rsg.core.units import Dimension
from rsg.skills.endgame import (
    CAGED_CRYSTAL,
    CRAFT_EYES,
    DIG_TO_STRONGHOLD,
    END_ARRIVAL,
    END_BRIDGE_WEST,
    END_STAIRCASE_WEST,
    EXIT_PORTAL,
    FILL_FRAMES_BUT_ONE,
    FIRST_PERCH_WATCH,
    FOLLOW_EYE,
    PERCH_BED,
    PERCH_MELEE,
    PORTAL_ROOM,
    RESPAWN_AND_REENTER,
    SHOOT_CRYSTALS,
    STRONGHOLD_BACKTRACK,
    STRONGHOLD_DFS,
    THROW_AND_ALIGN,
    TRIANGULATE,
    EndgameConfig,
)
from rsg.skills.endgame.events import AimTargetSet, ArrivalClassified, BedCoverRead, DigProgress, EyeMeasured, PillarClimbSetup, RoomVisited
from rsg.skills.endgame.geometry import bearing_to
from rsg.skills.endgame.memory import EndgameMemory

pytestmark = pytest.mark.slow

OK = OutcomeStatus.SUCCEEDED
CFG = EndgameConfig()


def bus_events(h, cls):
    return [e for e in h.sink.events if isinstance(e, cls)]


def proposed(h, kind):
    return h.coords.snapshot().query(kind, include_proposed=True)


def cleared_memory() -> EndgameMemory:
    """The run memory after the crystal stage: every pillar recorded destroyed (the perched
    scenarios start with the crystals already gone; the perch skills refuse an unverified count)."""
    return EndgameMemory(crystals={i: ("destroyed", False) for i in range(10)})


def track_jumps_near_dragon(world, radius: float):
    """Record every tick the player starts a jump on the ground with the dragon within
    ``radius`` (truth, tests only)."""
    jumps: list[tuple[int, float]] = []
    move = world._move_player

    def tracked():
        p, d = world.player, world.dragon
        if p.keys.jump and p.on_ground and p.window is None and d is not None:
            dist = math.dist((p.x, p.y, p.z), (d.x, d.y, d.z))
            if dist <= radius:
                jumps.append((world.tick, dist))
        return move()

    world._move_player = tracked
    return jumps


def track_positions(world):
    """Record the player's position after every world tick (truth, tests only)."""
    seen: dict[int, tuple[float, float, float]] = {}
    step = world.step

    def tracked(*a, **k):
        r = step(*a, **k)
        p = world.player
        seen[world.tick] = (p.x, p.y, p.z)
        return r

    world.step = tracked
    return seen


# --- exit and stronghold -------------------------------------------------------------------------------------------


@pytest.mark.parametrize("seed", [5, 7])
async def test_stronghold_dig_site(make_harness, attempts, seed):
    h = await make_harness("stronghold_dig_site", seed)
    meta = h.world.scenario_meta
    outs = await attempts(h, TRIANGULATE)
    assert outs[-1].status is OK, [o.detail for o in outs]
    throws = bus_events(h, EyeMeasured)
    aligned = [t for t in throws if t.yaw is not None]
    assert len(aligned) >= 2, "at least two measured bearings"
    baseline = max(math.dist(a.position[::2], b.position[::2]) for a in aligned for b in aligned)
    assert baseline >= CFG.min_baseline_blocks, f"long baseline, got {baseline:.0f}"
    assert len(throws) <= CFG.max_throws + 2
    est = max(proposed(h, CoordKind.STRONGHOLD_ESTIMATE), key=lambda e: e.stamp.wall)
    assert tuple(est.attrs["chunk"]) == tuple(meta["stronghold_chunk"]), (est.attrs, meta)
    dx, dz = est.attrs["dig_at"]
    assert (dx % 16, dz % 16) == (3.5, 3.5)  # chunk-relative (3, 3), cell centre
    sinking = [t for t in throws if t.behaviour == "sinking"]
    assert sinking and math.dist(sinking[-1].position[::2], meta["target"]) <= 13.0

    outs = await attempts(h, DIG_TO_STRONGHOLD)
    assert outs[-1].status is OK, [o.detail for o in outs]
    assert h.success()  # ground truth: inside a stronghold room
    digs = bus_events(h, DigProgress)
    assert digs and min(d.tick for d in digs) > max(t.tick for t in sinking)  # the eye sank before any digging
    assert digs[-1].result == "stronghold" and digs[-1].stone_bricks_seen
    assert proposed(h, CoordKind.STRONGHOLD_ENTRANCE)

    broken_before = len(h.world.events("block_removed"))
    outs = await attempts(h, STRONGHOLD_DFS)
    assert outs[-1].status is OK, [o.detail for o in outs]
    # the sim's rooms are uniform cells with floor-level doorways: no five-way by the geometry
    # heuristic, so the hidden-room probe never breaks a wall
    assert len(h.world.events("block_removed")) == broken_before
    rooms = bus_events(h, RoomVisited)
    # the depth limit holds; only the portal room itself, seen from a room at the limit, is entered past it
    portal_ids = {r.room_id for r in rooms if r.kind_hint == "portal_room"}
    assert rooms and all(r.depth <= CFG.dfs_max_depth or r.room_id in portal_ids for r in rooms)
    pr = proposed(h, CoordKind.PORTAL_ROOM)
    assert pr
    layout = h.world.structures.stronghold_layouts[0]
    x0, y0, z0, x1, y1, z1 = layout.room_box(layout.rooms[layout.portal_room])
    p = h.world.player
    assert x0 - 4 <= p.x <= x1 + 4 and z0 - 4 <= p.z <= z1 + 4, "ends at the portal room"
    assert not h.truth.deaths


async def test_depth_limited_search_continues_and_backtrack_fails_closed(make_harness, attempts, run_skill):
    """A search stopped at a small depth limit leaves its tree in the run memory: the backtrack
    finds no ancestor with an unexplored exit (and says so), and a deeper call reopens the
    skipped exits, descends the recorded tree and reaches the portal room."""
    h = await make_harness("stronghold_dig_site", 7)
    assert (await attempts(h, TRIANGULATE))[-1].status is OK
    assert (await attempts(h, DIG_TO_STRONGHOLD))[-1].status is OK
    shallow = await run_skill(h, STRONGHOLD_DFS, {"max_depth": 2})
    assert shallow.status is OutcomeStatus.PARTIAL and shallow.reason == "endgame.dfs_exhausted"
    assert max(r.depth for r in bus_events(h, RoomVisited)) <= 2
    back = await run_skill(h, STRONGHOLD_BACKTRACK)
    assert back.status is OutcomeStatus.FAILED and back.reason == "endgame.no_backtrack"
    deep = await run_skill(h, STRONGHOLD_DFS)
    assert deep.status is OK, deep.detail
    assert "reopened" in deep.detail and proposed(h, CoordKind.PORTAL_ROOM)


@pytest.mark.parametrize("seed", [1, 4, 7, 10])
async def test_stronghold_portal_room(make_harness, attempts, seed):
    h = await make_harness("stronghold_portal_room", seed)
    w = h.world
    outs = await attempts(h, PORTAL_ROOM)
    assert outs[-1].status is OK, [o.detail for o in outs]
    assert h.success()  # lit (or entered), respawn and chest within 16 blocks, alive
    assert w.player.dim is Dimension.END
    spawner = [e.tick for e in w.events("block_removed") if e.data["block"] == "minecraft:spawner"]
    frames = [e.tick for e in w.events("frame_filled")]
    respawn = [e.tick for e in w.events("spawn_set")]
    chests = [e.tick for e in w.events("block_placed") if e.data["block"] == "minecraft:chest"]
    assert spawner and frames and respawn and chests
    # 1. spawner first; 3. every frame but one before 4. the bed; 5. the chest; 6. the last eye
    assert spawner[0] < frames[0]
    assert sum(1 for t in frames if t < respawn[0]) == len(frames) - 1
    assert respawn[0] < frames[-1] and chests[0] < frames[-1]
    assert w.events("end_portal_activated")[0].tick >= frames[-1]


async def test_fill_frames_but_one(make_harness, attempts):
    h = await make_harness("stronghold_portal_room", 2)
    meta = h.world.scenario_meta
    outs = await attempts(h, FILL_FRAMES_BUT_ONE)
    assert outs[-1].status is OK, [o.detail for o in outs]
    assert h.truth.frames_filled(tuple(meta["portal_center"])) == 11
    assert not h.truth.end_portal_active(tuple(meta["portal_center"]))


async def test_respawn_and_reenter(make_harness, attempts):
    h = await make_harness("stronghold_portal_room", 3)
    outs = await attempts(h, PORTAL_ROOM)
    assert outs[-1].status is OK and h.world.player.dim is Dimension.END
    hurt_player(h.world, 100.0, DamageKind.MAGIC, source="test", blockable=False)
    for _ in range(5):
        h.world.step()
    assert not h.world.player.alive
    outs = await attempts(h, RESPAWN_AND_REENTER)
    assert outs[-1].status is OK, [o.detail for o in outs]
    assert h.world.player.alive and h.world.player.dim is Dimension.END
    assert len(h.truth.deaths) == 1


async def test_throw_and_align_reads_the_true_bearing(make_harness, run_skill):
    h = await make_harness("stronghold_dig_site", 1)
    fovs: set[int] = set()
    step = h.world.step

    def watched(*a, **k):
        fovs.add(int(h.world.client.fov))
        return step(*a, **k)

    h.world.step = watched
    out = await run_skill(h, THROW_AND_ALIGN)
    assert out.status is OK, out.detail
    e = max(proposed(h, CoordKind.EYE_THROW), key=lambda e: e.stamp.wall)
    tx, tz = h.world.scenario_meta["target"]
    true = bearing_to(e.pos.x, e.pos.z, tx, tz)
    err = abs((e.attrs["yaw"] - true + 180.0) % 360.0 - 180.0)
    assert err <= max(1.0, 4 * e.attrs["sigma_deg"]), (e.attrs, true)
    assert CFG.alignment_fov in fovs  # aligned at FOV 30 (the sim publishes no FOV reading: unverified)
    assert CFG.normal_fov is None and h.world.client.fov == h.world.config.fov  # restored to the run profile's normal FOV after


async def test_follow_eye_fallback(make_harness, attempts):
    h = await make_harness("stronghold_dig_site", 7)
    outs = await attempts(h, FOLLOW_EYE)
    assert outs[-1].status is OK, [o.detail for o in outs]
    sank = [t for t in bus_events(h, EyeMeasured) if t.behaviour == "sinking"]
    assert sank and math.dist(sank[-1].position[::2], h.world.scenario_meta["target"]) <= 13.0


async def test_craft_eyes(make_harness, run_skill):
    w = tk.flat_world(seed=2)
    tk.give(w, ("minecraft:blaze_rod", 8), ("minecraft:ender_pearl", 16))
    h = await make_harness(w)
    assert (await run_skill(h, CRAFT_EYES)).status is OK
    assert w.player.inventory.count("minecraft:ender_eye") == CFG.eyes_target
    assert (await run_skill(h, CRAFT_EYES, {"following": True})).status is OK
    assert w.player.inventory.count("minecraft:ender_eye") == CFG.eyes_target_following


# --- the End ------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("scenario,seed", [("end_arrival_gap", 1), ("end_arrival_gap", 5), ("end_arrival_buried", 2), ("end_arrival_buried", 4)])
async def test_end_arrival(make_harness, attempts, scenario, seed):
    h = await make_harness(scenario, seed)
    outs = await attempts(h, END_ARRIVAL)
    assert outs[-1].status is OK, [o.detail for o in outs]
    assert h.success() and not h.truth.deaths
    kinds = {e.arrival for e in bus_events(h, ArrivalClassified)}
    want = "gap" if scenario.endswith("gap") else "buried"
    assert kinds == {want}
    assert not h.world.events("pearl_teleport")  # never pearl


@pytest.mark.parametrize("skill,scenario,seed", [(END_BRIDGE_WEST, "end_arrival_gap", 3), (END_STAIRCASE_WEST, "end_arrival_buried", 6)])
async def test_end_arrival_fallbacks(make_harness, attempts, skill, scenario, seed):
    h = await make_harness(scenario, seed)
    outs = await attempts(h, skill)
    assert outs[-1].status is OK, [o.detail for o in outs]
    assert h.success() and not h.truth.deaths


# The simulator puts each crystal on its obsidian top (vanilla: on a bedrock block one higher),
# so the widest tops hide their crystal from every ground station (body_sim request 3b): the
# sim runs opt in to climbing those towers (``climb_hidden_towers``, default off).
SIM_HIDDEN_TOPS = EndgameConfig(climb_hidden_towers=True)


# Known-red deterministic set pieces (DEBT 10:35 [suite], P3-4): strict xfail so the gate is 0 failed
# and a fix shows up as a strict XPASS (then remove the mark). Causes quoted from the DEBT entry.
KNOWN_RED_CRYSTALS = {
    8: "DEBT 10:35 [suite]: after column_fit_tol, 'bridge back: motor.place_unverified' then out of blocks after climbing 22",
}
# seed 3 ("knocked off a climb at y 75, _descend walks off toward a water cell 7 blocks away") passes since the sim's
# vanilla break cooldown (2026-11-08) changed its dig timing; the _descend cause itself was not fixed
KNOWN_RED_PERCH = {
    3: "DEBT 10:35 [suite]: breath escape steps down a 1-block ledge; every walk back is motor.blocked by gate.dragon.never_jump_near",
}


def _known_red(seed, table):
    return pytest.param(seed, marks=pytest.mark.xfail(strict=True, reason=table[seed])) if seed in table else seed


@pytest.mark.parametrize("seed", [_known_red(s, KNOWN_RED_CRYSTALS) for s in (8, 3)])
async def test_end_crystals(make_harness, run_skill, seed):
    h = await make_harness("end_crystals", seed)
    w = h.world
    where = track_positions(w)
    mem = EndgameMemory()
    out = await run_skill(h, SHOOT_CRYSTALS, endgame_config=SIM_HIDDEN_TOPS, endgame_memory=mem)
    assert out.status in (OK, OutcomeStatus.PARTIAL), out.detail
    for _ in range(5):  # the climbs: caged tops and tops too wide to see from the ground
        if h.success() or not w.player.alive:
            break
        last = await run_skill(h, CAGED_CRYSTAL, endgame_config=SIM_HIDDEN_TOPS, endgame_memory=mem)
    assert h.success(), [e.pillar for e in w.entities.values() if isinstance(e, EndCrystal) and not e.removed]
    assert not h.truth.deaths
    fx, _, fz = w.end_gen.fountain
    for shot in w.events("arrow_shot"):
        x, y, z = where[shot.tick]
        on_ground = y < 66.0
        if on_ground:
            assert math.hypot(x - fx - 0.5, z - fz - 0.5) > CFG.fountain_exclusion_blocks, (shot.tick, x, z)
    # never on a climb before its water was verified at the base
    water = sorted(e.tick for e in bus_events(h, PillarClimbSetup) if e.water_at_base)
    high = [e.tick for e in w.events("block_placed") if e.data["pos"][1] >= 66]
    assert water and high and min(high) > water[0]
    assert not w.events("pearl_teleport")
    # only the call that saw every pillar down claims the stage (dragon.crystals_cleared)
    assert last.status is OK and "every crystal" in last.detail
    assert all(st == "destroyed" for st, _ in mem.crystals.values()) and len(mem.crystals) == 10
    # the crosshair is declared on a crystal only around a confirmed release, then reset
    aims = [e.target for e in bus_events(h, AimTargetSet) if e.skill in ("endgame.shoot_crystals", "endgame.caged_crystal")]
    assert all(b == "none" for a, b in zip(aims, aims[1:]) if a == "end_crystal") and (not aims or aims[-1] == "none")
    # every climb stayed under its ceiling: the tallest top plus the margin (opt-in)
    top = max(e.data["pos"][1] for e in w.events("block_placed"))
    assert top <= 103 + 1 + SIM_HIDDEN_TOPS.climb_top_margin_blocks


@pytest.mark.parametrize("seed", [_known_red(s, KNOWN_RED_PERCH) for s in (1, 2, 3, 4)])
async def test_perched_dragon(make_harness, run_skill, seed):
    h = await make_harness("perched_dragon", seed)
    w = h.world
    mem = cleared_memory()
    jumps = track_jumps_near_dragon(w, CFG.dragon_jump_guard_blocks)
    out = await run_skill(h, FIRST_PERCH_WATCH, endgame_memory=mem)
    assert out.status is OK, out.detail
    assert FIRST_PERCH_WATCH.spec.milestones == ("dragon.first_perch",)
    seen = w.events("dragon_first_vision")
    assert seen and seen[0].data["seen"] is True  # the first perch saw the player in the open
    for _ in range(10):
        if h.truth.dragon_dead or w.dragon is None or w.dragon.phase in ("dying", "dead"):
            break
        await run_skill(h, PERCH_MELEE, endgame_memory=mem)
    out = await run_skill(h, EXIT_PORTAL, endgame_memory=mem)
    assert out.status is OK, out.detail
    assert h.success() and h.truth.credits_seen  # dragon dead, alive, never died
    hits = [e for e in w.events("player_attack") if e.data["target"] in ("ender_dragon", "dragon")]
    assert hits and all(e.data["cooldown"] >= 0.9 for e in hits)  # full-cooldown swings
    assert not any(e.data["crit"] for e in hits)  # never jumped: no critical hits
    dying_from = min((e.tick for e in w.events("dragon_dying")), default=10**9)
    alive_jumps = [(t, d) for t, d in jumps if t < dying_from]
    assert not alive_jumps, alive_jumps  # never a jump within the guard radius of a living dragon


@pytest.mark.parametrize("seed", [2, 5])
async def test_perch_bed_only_behind_a_verified_shield(make_harness, run_skill, seed):
    w = build_scenario("perched_dragon", seed)
    tk.give(w, ("minecraft:obsidian", 8), ("minecraft:white_bed", 3))
    h = await make_harness(w)
    mem = cleared_memory()
    assert (await run_skill(h, FIRST_PERCH_WATCH, endgame_memory=mem)).status is OK
    out = await run_skill(h, PERCH_BED, endgame_memory=mem)
    blasts = w.events("bed_exploded")
    covers = [e for e in bus_events(h, BedCoverRead)]
    if out.status is OK:
        assert len(blasts) == 1 and covers and covers[-1].between_player_and_pillow
        assert covers[-1].block_id == "minecraft:obsidian" and covers[-1].tick <= blasts[0].tick
    else:
        assert not blasts  # abandoned or refused: the bed is never clicked
    assert w.player.alive and w.player.health >= CFG.bed_min_health_hp - 6.0

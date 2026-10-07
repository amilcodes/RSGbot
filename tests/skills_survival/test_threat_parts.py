"""The threat response's building blocks on SimBody: terrain reading, tunnel plugs, wall pockets,
the shield wall, and the skill's fail-safe branches (unknown detections seal, never fight)."""

import math

import pytest

from rsg.bodies.sim import testkit as tk
from rsg.core.events import SkillStarted
from rsg.core.outcome import OutcomeStatus
from rsg.core.units import Dimension
from rsg.motor.geometry import Heading
from rsg.skills.survival import THREAT_RESPONSE, SurvivalSkill
from rsg.skills.survival.base import make_spec
from rsg.skills.survival.builder import Builder
from rsg.skills.survival.combat import ShieldStance
from rsg.skills.survival.defence import shield_wall
from rsg.skills.survival.events import ThreatAssessed
from rsg.skills.survival.plugs import find_wall, plug_cells, pocket_into_wall, plug_toward
from rsg.skills.survival.terrain import TerrainKind, read_terrain

OW = Dimension.OVERWORLD


def probe_skill(body):
    return SurvivalSkill(make_spec("survival.test_probe", "test", None, 600, 4000), body)


def tunnel_world(seed=1, **cfg):
    w = tk.flat_world(seed=seed, day_time=18000, **cfg)
    tk.fill(w, -4, 70, -20, 4, 74, 20, "minecraft:stone")
    tk.fill(w, 0, 70, -20, 0, 71, 20, "minecraft:air")
    tk.place_player(w, 0.5, 70, 0.5, yaw=0.0)
    tk.give(w, ("minecraft:cobblestone", 32), ("minecraft:stone_pickaxe", 1), ("minecraft:stone_axe", 1), ("minecraft:bread", 8))
    return w


def name(w, x, y, z):
    return w.block_name(OW, x, y, z)


async def test_terrain_reads_tunnel_cave_and_open(make_harness, run_skill):
    got = {}

    async def body(run, _p):
        t = await read_terrain(run, Builder(run))
        got["t"] = t
        return run.succeeded("read")

    h = await make_harness(tunnel_world())
    await run_skill(h, probe_skill(body))
    t = got["t"]
    assert t.kind is TerrainKind.TUNNEL_1W and t.axis in (Heading.SOUTH, Heading.NORTH) and t.roofed is True
    assert t.near_lava is False and t.edge is False and not t.hazardous

    w = tk.flat_world(seed=2)  # open sky
    h = await make_harness(w)
    await run_skill(h, probe_skill(body))
    assert got["t"].kind is TerrainKind.OPEN and got["t"].roofed is False

    w = tk.flat_world(seed=3)
    tk.fill(w, -6, 72, -6, 6, 72, 6, "minecraft:stone")  # a roof two above the floor: a cave room
    h = await make_harness(w)
    await run_skill(h, probe_skill(body))
    assert got["t"].kind is TerrainKind.CAVE


def test_plug_cells_order_far_layer_first_centre_column_first():
    from rsg.core.units import BlockPos

    cells = plug_cells(BlockPos(0, 70, 0), Heading.NORTH, 2, width=3)
    assert cells[:2] == [BlockPos(0, 70, -2), BlockPos(0, 71, -2)]  # far layer, centre, feet then head
    assert len(cells) == 12 and cells[6:8] == [BlockPos(0, 70, -1), BlockPos(0, 71, -1)]


async def test_plug_toward_closes_a_tunnel_end_two_thick(make_harness, run_skill):
    async def body(run, _p):
        await plug_toward(run, Builder(run), Heading.NORTH)
        return run.succeeded("plugged")

    w = tunnel_world()
    h = await make_harness(w)
    out = await run_skill(h, probe_skill(body))
    assert out.status is OutcomeStatus.SUCCEEDED, out.detail
    for z in (-1, -2):
        for y in (70, 71):
            assert name(w, 0, y, z) == "minecraft:cobblestone", (y, z)
    assert name(w, 0, 70, 1) == "minecraft:air"  # the other end stays open


async def test_pocket_into_a_wall_plugged_behind(make_harness, run_skill):
    async def body(run, _p):
        found = await find_wall(run, avoid=[0.0], max_blocks=16.0)  # never toward south (the threat)
        assert found is not None and found[0] is not Heading.SOUTH
        res = await pocket_into_wall(run, Builder(run), *found)
        run.data["depth"] = res.depth
        return run.succeeded(f"pocket {res.depth} deep")

    w = tk.flat_world(seed=4)
    tk.fill(w, 6, 70, -8, 9, 73, 8, "minecraft:stone")  # a rock face 6 blocks east
    tk.give(w, ("minecraft:cobblestone", 16), ("minecraft:stone_pickaxe", 1))
    tk.place_player(w, 0.5, 70, 0.5, yaw=0.0)
    h = await make_harness(w)
    out = await run_skill(h, probe_skill(body))
    assert out.status is OutcomeStatus.SUCCEEDED, out.detail
    p = w.player
    assert math.floor(p.x) >= 7  # inside the rock
    # rock or the plug on every side at feet and head height
    x, z = math.floor(p.x), math.floor(p.z)
    for dx, dz in ((1, 0), (-1, 0), (0, 1), (0, -1)):
        for y in (70, 71):
            assert name(w, x + dx, y, z + dz) != "minecraft:air", (dx, dz, y)


async def test_shield_wall_blocks_a_zombie_in_front(make_harness, run_skill):
    async def body(run, _p):
        st = ShieldStance(run)
        r = await shield_wall(run, st, ("zombie",), max_s=6.0, quiet_s=30.0, bearing=180.0)
        run.data["hits"] = r.hits
        return run.succeeded(f"{r.hits} hits")

    w = tk.flat_world(seed=5, day_time=18000)
    tk.place_player(w, 0.5, 70, 0.5, yaw=0.0)
    w.player.inventory.offhand = __import__("rsg.bodies.sim.inventory", fromlist=["SimStack"]).SimStack("minecraft:shield", 1)
    tk.give(w, ("minecraft:stone_axe", 1))
    z = w.spawn_mob("zombie", OW, (0.5, 70.0, -8.5), persistent=True)
    z.aggro = True
    h = await make_harness(w)
    health0 = w.player.health
    await run_skill(h, probe_skill(body))
    assert w.player.health >= health0 - 2.5  # at most the hit before the shield came up
    assert any(e.key == "subtitles.item.shield.block" for e in w.sounds)


async def test_unknown_detections_seal_the_tunnel_and_never_hand_on_a_fight(make_harness, run_skill):
    w = tunnel_world(seed=6, perception_dropout={"detections": 1.0})
    z = w.spawn_mob("zombie", OW, (0.5, 70.0, -8.5), persistent=True)
    h = await make_harness(w)
    assessed = []
    h.bus.subscribe(lambda e: assessed.append(e) if isinstance(e, ThreatAssessed) else None)
    cue = {"mob_class": "zombie", "severity": "presence", "arrow": "both", "yaw": 0.0, "health": 20.0}
    out = await run_skill(h, THREAT_RESPONSE, {"cues": [cue]})
    assert assessed and assessed[-1].row == "T3" and assessed[-1].follow_up_skill is None
    assert not [e for e in w.truth if e.kind == "player_attack"]
    # both ends plugged (the zombie could be either way)
    assert name(w, 0, 70, -1) == "minecraft:cobblestone" and name(w, 0, 70, 1) == "minecraft:cobblestone"
    assert out.status in (OutcomeStatus.SUCCEEDED, OutcomeStatus.PARTIAL), out.detail


async def test_force_seal_never_localises_by_turning(make_harness, run_skill):
    w = tunnel_world(seed=7)
    h = await make_harness(w)
    out = await run_skill(h, THREAT_RESPONSE, {"force_seal": True})
    assert out.status is OutcomeStatus.SUCCEEDED, out.detail
    assert name(w, 0, 70, -1) == "minecraft:cobblestone" and name(w, 0, 70, 1) == "minecraft:cobblestone"


@pytest.mark.parametrize("seed", [1, 2, 3])
async def test_a_zombie_heard_behind_in_a_tunnel_is_plugged_off(make_harness, run_skill, seed):
    w = tunnel_world(seed=seed)
    z = w.spawn_mob("zombie", OW, (0.5, 70.0, -8.5), persistent=True)
    h = await make_harness(w)
    cue = {"mob_class": "zombie", "severity": "presence", "arrow": "both", "yaw": 0.0, "health": 20.0}
    out = await run_skill(h, THREAT_RESPONSE, {"cues": [cue]})
    assert out.status is OutcomeStatus.SUCCEEDED, out.detail
    assert "T12" in out.detail and w.player.health == 20.0
    assert name(w, 0, 70, -1) == "minecraft:cobblestone" and name(w, 0, 71, -2) == "minecraft:cobblestone"
    assert not z.removed and z.z < -2.0  # walled off behind the plug, not fought


# --- review fixes: never two at once, never blind running, never guessing where the mob is -------------------------


def _shield(w):
    from rsg.bodies.sim.inventory import SimStack

    w.player.inventory.offhand = SimStack("minecraft:shield", 1)


async def test_two_mobs_too_close_to_build_are_never_handed_a_fight(make_harness, run_skill):
    """T16 with two zombies within building distance (no blocks for a pillar, no contact yet): the shield,
    never a fight against two (``max_hostiles_engaged`` 1)."""
    w = tk.flat_world(seed=11, day_time=18000)
    tk.fill(w, -8, 73, -8, 8, 73, 8, "minecraft:stone")  # a cave roof: no sun
    tk.place_player(w, 0.5, 70, 0.5, yaw=0.0)
    _shield(w)
    tk.give(w, ("minecraft:cobblestone", 2), ("minecraft:stone_axe", 1), ("minecraft:bread", 4))
    for x in (-1.5, 2.5):
        z = w.spawn_mob("zombie", OW, (x, 70.0, 3.5), persistent=True)
        z.aggro = True
    h = await make_harness(w)
    assessed = []
    h.bus.subscribe(lambda e: assessed.append(e) if isinstance(e, ThreatAssessed) else None)
    cue = {"mob_class": "zombie", "severity": "presence", "arrow": "none", "yaw": 0.0, "health": 20.0, "tick": 0}
    await run_skill(h, THREAT_RESPONSE, {"cues": [cue]})
    assert assessed and assessed[0].row == "T16" and assessed[0].count == 2
    assert all(e.follow_up_skill != "survival.fight_threat" for e in assessed), [(e.row, e.follow_up_skill) for e in assessed]


async def test_bolt_never_runs_on_an_unknown_hazard_reading(make_harness, run_skill):
    from rsg.skills.survival.defence import bolt

    got = {}

    async def body(run, _p):
        s, moved = await bolt(run, 0.0, 12)
        got["moved"] = moved
        return run.succeeded("bolted")

    w = tk.flat_world(seed=12, perception_dropout={"hazards": 1.0})
    tk.place_player(w, 0.5, 70, 0.5, yaw=0.0)
    h = await make_harness(w)
    await run_skill(h, probe_skill(body))
    assert got["moved"] < 0.2  # stood: the shield is the caller's answer


async def test_a_tunnel_plug_short_of_blocks_never_runs_blind_toward_the_other_end(make_harness, run_skill):
    """Blind in a 1-wide tunnel with one block: no plug can close, and that says nothing about where the
    zombie is: the shield toward the cue, never a sprint down the unchecked end."""
    w = tk.flat_world(seed=13, day_time=18000, perception_dropout={"detections": 1.0})
    tk.fill(w, -4, 70, -20, 4, 74, 20, "minecraft:stone")
    tk.fill(w, 0, 70, -20, 0, 71, 20, "minecraft:air")
    tk.place_player(w, 0.5, 70, 0.5, yaw=0.0)
    _shield(w)
    tk.give(w, ("minecraft:cobblestone", 1), ("minecraft:stone_pickaxe", 1), ("minecraft:bread", 4))
    w.spawn_mob("zombie", OW, (0.5, 70.0, -8.5), persistent=True)
    h = await make_harness(w)
    z0 = w.player.z
    cue = {"mob_class": "zombie", "severity": "presence", "arrow": "both", "yaw": 0.0, "health": 20.0, "tick": 0}
    out = await run_skill(h, THREAT_RESPONSE, {"cues": [cue]}, budget=900)
    assert abs(w.player.z - z0) < 1.5, out.detail  # no flight down the tunnel
    assert not [e for e in w.truth if e.kind == "player_attack"]



# --- T3s: a re-offered bare hit (I1, live 2026-10-07: a fall read as a hit; the supervisor re-ran the response
# with the same cue after each 120 s timeout, three times) -------------------------------------------------------


def _hit_world(seed: int):
    w = tk.flat_world(seed=seed, day_time=6000, perception_dropout={"detections": 1.0})
    tk.place_player(w, 0.5, 70, 0.5, yaw=135.0)
    tk.give(w, ("minecraft:cobblestone", 32), ("minecraft:stone_pickaxe", 1), ("minecraft:bread", 8))
    w.player.health, w.player.hunger = 17.0, 12  # no natural regeneration while the response runs
    return w


OLD = -40 * 20  # the body's clock starts at 0 with the response: a cue 40 s old


def _hit_cue(tick: int, health: float = 17.0) -> dict:
    return {"alarm_id": "alarm.hit_taken", "severity": "damage", "arrow": "none", "yaw": 135.0, "pitch": 55.1, "health": health, "tick": tick}


async def _respond(make_harness, run_skill, w, cue):
    h = await make_harness(w)
    assessed = []
    h.bus.subscribe(lambda e: assessed.append(e) if isinstance(e, ThreatAssessed) else None)
    out = await run_skill(h, THREAT_RESPONSE, {"cues": [cue]}, budget=2400)
    return out, assessed


async def test_a_reoffered_bare_hit_ends_at_once(make_harness, run_skill):
    w = _hit_world(1)
    out, assessed = await _respond(make_harness, run_skill, w, _hit_cue(OLD))
    assert out.status is OutcomeStatus.SUCCEEDED and "no threat" in out.detail, (out.reason, out.detail)
    assert assessed and assessed[-1].row == "T3s" and assessed[-1].resolved and assessed[-1].follow_up_skill is None
    assert out.ticks_used < 100, out.ticks_used  # was the whole 2400-tick budget, three times
    assert w.player.inventory.count("minecraft:cobblestone") == 32  # nothing built


@pytest.mark.parametrize(
    "case",
    ["fresh", "hurt_since", "with_a_class"],
)
async def test_a_fresh_or_explained_hit_is_not_stale(make_harness, run_skill, case):
    """A recent hit, health lost since the cue, or a cue with a mob class keeps the full response."""
    w = _hit_world(2)
    cue = _hit_cue(OLD)
    if case == "fresh":
        cue = _hit_cue(-20)
    elif case == "hurt_since":
        cue = _hit_cue(OLD, health=19.0)
    else:
        cue = {**cue, "mob_class": "zombie"}
    out, assessed = await _respond(make_harness, run_skill, w, cue)
    assert assessed and assessed[0].row != "T3s"

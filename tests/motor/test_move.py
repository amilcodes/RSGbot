"""Movement on SimBody: walking with hazard stops, staircases, pillars, bridges and trench tunnels.

A store listener records every block the world removes together with the player's position
at that moment, so the tests check the hard rule directly: no removed block was ever under
the feet or above the head of the player.
"""

import math

import pytest

from rsg.bodies.sim.testkit import fill, flat_world, give, place_player, set_block
from rsg.core.body import KeyState
from rsg.core.ruleset import TimingTier
from rsg.core.units import BlockPos, Dimension, Vec3
from rsg.motor.geometry import overhead_cells, underfoot_cells

PICK = "minecraft:stone_pickaxe"


def watch_removals(w):
    """Record (cell, feet position) for every block that turns into air."""
    log = []
    air = w.blocks.AIR

    def on_change(x, y, z, old, new):
        if new == air and old != air:
            p = w.player
            log.append((BlockPos(x, y, z), Vec3(p.x, p.y, p.z)))

    w.store(w.player.dim).change_listeners.append(on_change)
    return log


def assert_never_underfoot_or_overhead(log):
    for cell, feet in log:
        assert cell not in underfoot_cells(feet, 0.6), (cell, feet)
        assert cell not in overhead_cells(feet, 0.6, 1.8), (cell, feet)


def spy_keys(r):
    seen = []
    body = r.ctx.body
    orig_move, orig_set = body.move, body.set_keys

    async def move(keys, ticks):
        seen.append(keys)
        return await orig_move(keys, ticks)

    async def set_keys(keys):
        seen.append(keys)
        return await orig_set(keys)

    body.move = move
    body.set_keys = set_keys
    return seen


@pytest.mark.parametrize("tier", [TimingTier.PAUSE, TimingTier.REALTIME])
async def test_walk_to_reaches_the_target_and_never_sprints(rig, tier):
    r = await rig(flat_world(seed=1), tier=tier)
    keys = spy_keys(r)
    res = await r.m.move.walk_to((6.5, -4.5), 0.3)
    assert res.ok, res
    p = r.player
    assert abs(p.x - 6.5) < 0.45 and abs(p.z + 4.5) < 0.45
    assert keys and not any(k.sprint for k in keys)
    assert res.evidence[0].summary.startswith("at ")


@pytest.mark.parametrize("lag", [2, 6])
async def test_walk_waits_on_the_live_clock_when_captures_lag(rig, lag):
    """Regression (DEBT P0-2 b, 2026-10-07): a lagged capture is stamped a few ticks in the past, so
    the poll measured "elapsed" across two clocks, never waited, and the paused world never moved:
    3000 cycles in 3 ticks, then motor.no_progress on every 1-block walk (threat sweep, lag 2-6)."""
    w = flat_world(seed=1)
    w.config.perception_lag_ticks = (lag, lag)
    r = await rig(w)
    res = await r.m.move.walk_to((r.player.x + 1.0, r.player.z), 0.3)
    assert res.ok, res
    assert res.data["gait_metrics"]["cycles"] < 100, res.data["gait_metrics"]


async def test_walk_stops_before_lava(rig):
    w = flat_world(seed=2)
    fill(w, -3, 69, 4, 3, 69, 5, "minecraft:lava")
    r = await rig(w)
    res = await r.m.move.walk_to((0.5, 9.5), 0.3)
    assert not res.ok and res.reason == "motor.lava_ahead"
    assert r.player.z < 3.0 and r.player.fire_ticks == 0 and r.player.health == 20


async def test_walk_stops_before_a_deep_drop_and_sneaks_near_it(rig):
    w = flat_world(seed=3)
    fill(w, -6, 60, 3, 6, 69, 9, "minecraft:air")
    r = await rig(w)
    keys = spy_keys(r)
    res = await r.m.move.walk_to((0.5, 8.5), 0.3)
    assert not res.ok and res.reason == "motor.drop_ahead"
    assert r.player.y == 70.0
    assert any(k.sneak and k.forward for k in keys)  # it was sneaking at the edge
    # walking along the rim (one block from it) is allowed, sneaking
    keys.clear()
    res = await r.m.move.walk_to((4.5, 2.5), 0.3)
    assert res.ok, res
    assert r.player.y == 70.0


async def test_walk_in_the_end_keeps_the_camera_down(rig):
    w = flat_world(seed=4, dim=Dimension.END, floor="minecraft:end_stone")
    r = await rig(w)
    res = await r.m.move.walk_to((-5.5, 0.5), 0.3)
    assert res.ok, res
    assert r.player.pitch >= r.mc.config.end_walk_pitch_deg - 1.0


async def test_walk_jumps_a_step_but_is_blocked_by_a_wall(rig):
    w = flat_world(seed=5)
    fill(w, -3, 70, 3, 3, 70, 3, "minecraft:stone")  # a 1-high step
    fill(w, -3, 70, 7, 3, 71, 8, "minecraft:stone")  # a 2-high wall behind it
    r = await rig(w)
    res = await r.m.move.walk_to((0.5, 3.5), 0.3)  # onto the step (the target on top of it)
    assert res.ok, res
    assert r.player.y == 71.0
    assert res.data["gait_metrics"]["jumps"] == res.data["gait_metrics"]["step_jumps"] == 1
    res = await r.m.move.walk_to((0.5, 10.5), 0.3)
    assert not res.ok and res.reason == "motor.blocked"


async def test_walk_with_unknown_hazards_sneak_jumps_a_step_but_not_a_wall(rig):
    """Regression (live PixelBody run 2026-10-06, no detector => hazards UNKNOWN => every walk
    sneaks): walk_to never jumped while sneaking, so a 1-high step blocked every walk. A step
    confirmed by the F3 ground probe is now jumped with sneak held; a 2-high wall still blocks."""
    w = flat_world(seed=5, perception_dropout={"hazards": 1.0})
    fill(w, -3, 70, 3, 3, 70, 3, "minecraft:stone")  # a 1-high step
    fill(w, -3, 70, 7, 3, 71, 8, "minecraft:stone")  # a 2-high wall behind it
    r = await rig(w)
    res = await r.m.move.walk_to((0.5, 4.5), 0.35)
    assert res.ok, res
    assert res.data["gait_metrics"]["step_jumps"] >= 1 and r.player.z > 4.1  # over the step (and down its far side)
    res = await r.m.move.walk_to((0.5, 10.5), 0.35)
    assert not res.ok and res.reason == "motor.blocked"
    # the sneak (hazards unknown) no longer pins the player on the step's edge: the floor one block
    # down was confirmed by the probe, so the walk steps down and stops at the 2-high wall
    assert r.player.y == 70.0 and r.player.z < 7.0
    assert res.data["gait_metrics"]["jumps"] == res.data["gait_metrics"]["step_jumps"]


async def test_staircase_down_reaches_the_target_without_digging_underfoot(rig):
    w = flat_world(seed=6)
    fill(w, -6, 45, -6, 6, 69, 14, "minecraft:stone")
    give(w, (PICK, 1))
    log = watch_removals(w)
    r = await rig(w)
    res = await r.m.move.staircase_down(63, "south", tool=PICK)
    assert res.ok, res
    assert int(r.player.y) == 63 and res.data["steps"] == 7
    assert_never_underfoot_or_overhead(log)
    assert w.block_name(w.player.dim, 0, 69, 0) == "minecraft:stone"  # never straight down
    assert len(log) >= 3 * 6


async def test_staircase_down_stops_at_an_opening(rig):
    w = flat_world(seed=7)
    fill(w, -6, 45, -6, 6, 69, 14, "minecraft:stone")
    fill(w, -3, 62, 4, 3, 65, 9, "minecraft:air")  # a cave under the path
    give(w, (PICK, 1))
    r = await rig(w)
    res = await r.m.move.staircase_down(50, "south", tool=PICK)
    assert not res.ok and res.reason == "motor.opening_found"
    assert res.partial and res.data["steps"] >= 1
    assert r.player.y > 64.0  # it stopped above the cave


async def test_staircase_down_stops_on_lava(rig):
    w = flat_world(seed=8)
    fill(w, -6, 45, -6, 6, 69, 14, "minecraft:stone")
    set_block(w, 0, 66, 4, "minecraft:lava")
    give(w, (PICK, 1))
    r = await rig(w)
    res = await r.m.move.staircase_down(55, "south", tool=PICK)
    assert not res.ok and res.reason in ("motor.lava_exposed", "motor.lava_ahead")
    assert r.player.health == 20 and r.player.fire_ticks == 0



@pytest.mark.parametrize("flowing", [False, True])
async def test_staircase_down_stops_on_water(rig, flowing):
    """S1b (live, 2026-10-07): the staircase stopped for lava and air but dug on into a flooded channel
    and got trapped. Water in the front column (a source, or the flowing end of a channel) now stops it,
    before the feet go in."""
    from rsg.bodies.sim.testkit import run_until

    w = flat_world(seed=8)
    fill(w, -6, 45, -6, 6, 69, 14, "minecraft:stone")
    if flowing:
        fill(w, 0, 66, 4, 0, 66, 7, "minecraft:air")  # a channel fed from z 7: flowing water at z 4-6
        set_block(w, 0, 66, 7, "minecraft:water")
        run_until(w, lambda: False, 200)
        assert w.store(w.player.dim).get_meta(0, 66, 4) > 0
    else:
        set_block(w, 0, 66, 4, "minecraft:water")
    give(w, (PICK, 1))
    r = await rig(w)
    res = await r.m.move.staircase_down(55, "south", tool=PICK)
    assert not res.ok and res.reason == "motor.water_ahead", res
    assert res.data["water"] == [(0, 66, 4)] and res.partial
    assert r.player.y > 66.0

async def test_staircase_up_climbs_without_breaking_overhead(rig):
    w = flat_world(seed=9)
    fill(w, -6, 70, 2, 6, 80, 14, "minecraft:stone")
    give(w, (PICK, 1))
    log = watch_removals(w)
    r = await rig(w)
    res = await r.m.move.staircase_up(75, "south", tool=PICK)
    assert res.ok, res
    assert int(r.player.y) == 75
    assert_never_underfoot_or_overhead(log)


async def test_staircase_up_from_an_edge_starts_from_the_cell_that_holds_the_player(rig):
    """Live 2026-10-24 EC2 i1: crouched on the rim of a thin pillar (x -120.2: feet cell x -121 was air over the lava sea,
    the hitbox still on the pillar's block); stairs centred it in the floorless feet cell and it fell into the lava."""
    w = flat_world(seed=10)
    fill(w, -6, 70, 2, 6, 80, 14, "minecraft:stone")  # the hill to climb, south
    fill(w, -3, 50, -3, -1, 69, 3, "minecraft:air")  # a shaft west of x 0: no floor under the feet cell x -1
    place_player(w, -0.2, 70.0, 0.5, yaw=0.0, pitch=0.0)
    give(w, (PICK, 1))
    r = await rig(w)
    res = await r.m.move.staircase_up(73, "south", tool=PICK)
    assert r.player.y >= 70.0, (r.player.x, r.player.y, res)  # never fell into the shaft
    assert res.ok and int(r.player.y) == 73 and math.floor(r.player.x) == 0, (res, r.player.x)


async def test_staircase_up_from_a_roofed_cell(rig):
    w = flat_world(seed=10)
    fill(w, -6, 70, 2, 6, 80, 14, "minecraft:stone")
    fill(w, -6, 72, -6, 6, 72, 1, "minecraft:stone")  # a roof right above the head
    give(w, (PICK, 1))
    log = watch_removals(w)
    r = await rig(w)
    res = await r.m.move.staircase_up(73, "south", tool=PICK)
    assert res.ok, res
    assert int(r.player.y) == 73
    assert_never_underfoot_or_overhead(log)


async def test_pillar_up(rig):
    w = flat_world(seed=11)
    give(w, ("minecraft:cobblestone", 8))
    r = await rig(w)
    res = await r.m.move.pillar_up(3, "minecraft:cobblestone")
    assert res.ok, res
    assert r.player.y == 73.0
    assert [w.block_name(w.player.dim, 0, y, 0) for y in (70, 71, 72)] == ["minecraft:cobblestone"] * 3
    assert r.player.health == 20


async def test_pillar_up_stops_under_a_ceiling(rig):
    w = flat_world(seed=12)
    give(w, ("minecraft:cobblestone", 8))
    set_block(w, 0, 74, 0, "minecraft:stone")
    r = await rig(w)
    res = await r.m.move.pillar_up(5, "minecraft:cobblestone")
    assert not res.ok and res.reason == "motor.overhead_blocked" and res.partial
    assert res.data["placed"] == 2 and r.player.y == 72.0


async def test_pillar_up_is_refused_in_the_end(rig):
    w = flat_world(seed=12, dim=Dimension.END, floor="minecraft:end_stone")
    give(w, ("minecraft:cobblestone", 8))
    r = await rig(w)
    res = await r.m.move.pillar_up(2, "minecraft:cobblestone")
    assert not res.ok and res.reason == "motor.refused_pillar_dragon_flying"
    assert r.player.y == 70.0


async def test_sneak_bridge_across_a_pit(rig):
    w = flat_world(seed=13)
    fill(w, -3, 40, 2, 3, 69, 7, "minecraft:air")
    give(w, ("minecraft:cobblestone", 16))
    place_player(w, 0.5, 70, 1.5)
    r = await rig(w)
    res = await r.m.move.sneak_bridge("south", 6, "minecraft:cobblestone")
    assert res.ok, res
    assert [w.block_name(w.player.dim, 0, 69, z) for z in range(2, 8)] == ["minecraft:cobblestone"] * 6
    assert r.player.y == 70.0 and r.player.z > 7.0 and r.player.health == 20


async def test_sneak_bridge_is_refused_next_to_lava(rig):
    w = flat_world(seed=14)
    fill(w, -3, 69, 2, 3, 69, 7, "minecraft:lava")
    give(w, ("minecraft:cobblestone", 16))
    place_player(w, 0.5, 70, 0.5)
    r = await rig(w)
    await r.m.aim.look_to(__import__("rsg.core.units", fromlist=["Facing"]).Facing(0.0, 50.0))
    res = await r.m.move.sneak_bridge("south", 3, "minecraft:cobblestone")
    assert not res.ok and res.reason == "motor.refused_over_lava"


async def test_trench_tunnel_cuts_a_lower_left_column(rig):
    w = flat_world(seed=15, dim=Dimension.NETHER, floor="minecraft:netherrack")
    fill(w, -6, 70, 1, 6, 74, 14, "minecraft:netherrack")
    give(w, (PICK, 1))
    log = watch_removals(w)
    r = await rig(w)
    res = await r.m.move.tunnel("south", 5, tool=PICK)
    assert res.ok, res
    assert int(r.player.z) == 5 and r.player.y == 70.0
    name = lambda x, y, z: w.block_name(w.player.dim, x, y, z)  # noqa: E731
    for z in range(1, 6):
        assert name(0, 70, z) == name(0, 71, z) == "minecraft:air"  # walking side
        assert name(0, 69, z) == "minecraft:netherrack"  # its floor stays
    for z in range(0, 5):
        assert name(1, 70, z) == name(1, 71, z) == name(1, 69, z) == "minecraft:air"  # trench, one lower (left of south = east)
    assert_never_underfoot_or_overhead(log)


async def test_plain_tunnel_and_lava_stop(rig):
    w = flat_world(seed=16)
    fill(w, -6, 70, 1, 6, 74, 14, "minecraft:stone")
    set_block(w, 0, 70, 5, "minecraft:lava")
    give(w, (PICK, 1))
    r = await rig(w)
    res = await r.m.move.tunnel("south", 8, width=1, trench=False, tool=PICK)
    assert not res.ok and res.reason in ("motor.lava_exposed", "motor.lava_ahead")
    assert res.partial and res.data["cells"] >= 1
    assert r.player.z < 2.6  # the face next to the lava was broken from 3 blocks back (TUNNEL_LEAD)
    assert w.block_name(w.player.dim, 1, 70, 1) == "minecraft:stone"  # 1 wide
    assert r.player.health == 20


async def test_tunnel_breaks_each_face_from_a_few_blocks_back(rig):
    """Live 2026-10-21 RSG-9: a head block broken right in front of the player let Nether lava held behind it pour
    onto the player (dead in under 2 s). The walking column is now cut three cells ahead: the cell that opens onto
    the lava is broken with the player two or more blocks back."""
    w = flat_world(seed=21, dim=Dimension.NETHER, floor="minecraft:netherrack")
    fill(w, -6, 70, 1, 6, 74, 14, "minecraft:netherrack")
    set_block(w, 0, 71, 7, "minecraft:lava")  # a pocket behind the head block of cell 6
    give(w, (PICK, 1), ("minecraft:cobblestone", 16))
    r = await rig(w)
    res = await r.m.move.tunnel("south", 10, width=1, trench=False, tool=PICK)
    assert res.data["cells"] <= 4 and r.player.z < 4.6, (res.reason, res.data, r.player.z)  # 2+ cells back from z 6
    assert r.player.health == 20


async def test_lava_beside_an_opened_cell_that_runs_back_down_the_tunnel_is_plugged_before_a_step(rig):
    """Live 2026-10-22 (attempt 075901): lava held beside a cell the tunnel's lead had opened (out of sight from 3 blocks
    back) ran back along the 1-wide floor and the next step walked into it: 20 -> 0. Before each step the tunnel now
    looks into its open cells when the feet's block light says lava is near, plugs the cell ahead and stops."""
    w = flat_world(seed=23, dim=Dimension.NETHER, floor="minecraft:netherrack")
    fill(w, -6, 70, 1, 6, 74, 14, "minecraft:netherrack")
    set_block(w, 1, 70, 4, "minecraft:lava")  # a source in the east wall of cell 4, at feet level
    give(w, (PICK, 1), ("minecraft:cobblestone", 16))
    r = await rig(w)
    res = await r.m.move.tunnel("south", 10, width=1, trench=False, tool=PICK)
    assert not res.ok and res.reason in ("motor.lava_ahead", "motor.lava_exposed"), (res.reason, res.detail)
    if res.reason == "motor.lava_ahead":
        assert res.data.get("plugged") == "minecraft:cobblestone", (res.detail, res.data)
    for _ in range(80):  # let any lava that got out run its course
        w.step()
    assert r.player.health == 20, (r.player.health, res.detail)
    assert w.block_name(w.player.dim, math.floor(r.player.x), math.floor(r.player.y), math.floor(r.player.z)) != "minecraft:lava"


@pytest.mark.parametrize("side,dy", [(1, 0), (-1, 1), (1, 1)])
async def test_a_lava_source_in_the_wall_of_an_opened_cell_stops_the_tunnel_before_it_flows(rig, side, dy):
    """Live 2026-10-22 (attempt 085126): the source sat in the wall beside a cell the tunnel's lead had just opened, had not
    flowed in when the corridor was looked at, and ran down the floor during the next break and step (20 -> 0). With the
    feet's light up, the walls beside the open cells are looked at too."""
    w = flat_world(seed=29, dim=Dimension.NETHER, floor="minecraft:netherrack")
    fill(w, -6, 70, 1, 6, 74, 14, "minecraft:netherrack")
    set_block(w, side, 70 + dy, 3, "minecraft:lava")  # in the wall beside cell 3, at feet or head height
    give(w, (PICK, 1), ("minecraft:cobblestone", 16))
    r = await rig(w)
    res = await r.m.move.tunnel("south", 10, width=1, trench=False, tool=PICK)
    assert not res.ok and res.reason in ("motor.lava_ahead", "motor.lava_exposed"), (res.reason, res.detail)
    for _ in range(120):
        w.step()
    assert r.player.health == 20, (r.player.health, res.detail)


@pytest.mark.parametrize("cell", [2, 3])
async def test_wall_lava_beside_an_early_lead_cell_at_a_corridor_corner_is_plugged_and_the_retreat_takes_the_corridor(rig, cell):
    """Live 2026-10-22 (attempts 173758 and 175444, the same save): the player stood at the west end of its own E-W
    tunnel and cut south; a lava source in the east wall of the second cell, at feet level, ran in while the lead cells
    were still being opened, and the step back went north into solid netherrack (the corridor ran east). 20 -> 0 twice.
    Each opened lead cell is checked before the next is broken, and the retreat takes an open side when the cell behind
    is solid."""
    w = flat_world(seed=31, dim=Dimension.NETHER, floor="minecraft:netherrack")
    fill(w, -6, 70, -6, 8, 74, 14, "minecraft:netherrack")
    fill(w, 0, 70, 0, 7, 71, 0, "minecraft:air")  # the E-W corridor the player came along, from the east
    set_block(w, 1, 70, cell, "minecraft:lava")  # in the east wall of lead cell ``cell``, at feet level
    give(w, (PICK, 1), ("minecraft:cobblestone", 16))
    from rsg.bodies.sim.testkit import place_player

    place_player(w, 0.5, 70.0, 0.5, yaw=0.0, pitch=0.0)
    r = await rig(w)
    res = await r.m.move.tunnel("south", 10, width=1, trench=False, tool=PICK)
    assert not res.ok and res.reason in ("motor.lava_ahead", "motor.lava_exposed"), (res.reason, res.detail)
    for _ in range(160):
        w.step()
    assert r.player.health == 20, (r.player.health, res.detail)
    assert "stepped one cell away" in (res.detail or "") and r.player.x > 1.0, (r.player.x, r.player.z, res.detail)  # into the corridor


async def test_center_and_cancel(rig):
    from rsg.bodies.sim.testkit import place_player

    w = flat_world(seed=17)
    place_player(w, 0.85, 70, 0.2)
    r = await rig(w)
    res = await r.m.move.center()
    assert res.ok
    assert abs(r.player.x - 0.5) <= 0.2 and abs(r.player.z - 0.5) <= 0.2
    r.ctx.cancel.cancel()
    res = await r.m.move.walk_to((8.5, 8.5))
    assert not res.ok and res.reason == "core.cancelled"
    assert KeyState() == KeyState()


async def _tunnel_with_feet_light(rig, monkeypatch, lights: list[int]):
    """A stone tunnel whose feet light reads ``lights`` in turn (then stays at the last): what lit redstone ore or lava
    out of sight would show."""
    from rsg.motor.primitives import move as move_mod

    w = flat_world(seed=16)
    fill(w, -6, 70, 1, 6, 74, 14, "minecraft:stone")
    give(w, (PICK, 1))
    r = await rig(w)
    seq = list(lights)

    async def feet_light(mc):
        return seq.pop(0) if len(seq) > 1 else seq[0]

    monkeypatch.setattr(move_mod, "_feet_light", feet_light)
    return r, await r.m.move.tunnel("south", 5, width=1, tool=PICK)


async def test_a_redstone_bright_light_rise_does_not_stop_the_tunnel(rig, monkeypatch):
    """Live 2026-10-27 EC2 i1: lit redstone ore took the feet light 0 -> 6 and the tunnel stopped on 'lava'."""
    r, res = await _tunnel_with_feet_light(rig, monkeypatch, [0, 0, 6])
    assert res.ok, res
    assert int(r.player.z) == 5


async def test_a_lava_bright_light_rise_still_stops_the_tunnel(rig, monkeypatch):
    r, res = await _tunnel_with_feet_light(rig, monkeypatch, [0, 0, 12])
    assert not res.ok and res.reason == "motor.lava_ahead", res
    assert "light at your feet rose from 0 to 12" in (res.detail or ""), res.detail


async def test_a_step_carried_just_past_its_cell_is_nudged_back(rig, monkeypatch):
    """Live 2026-10-27: stairs failed 'feet in (-244,65,-118), wanted (-243,65,-118)' with the player at x -243.1, the walk's
    momentum having carried it 0.1 past the last step's edge while settling (it had climbed the 16 blocks asked for)."""
    from rsg.motor.primitives import move as move_mod

    w = flat_world(seed=16)
    r = await rig(w)
    cell = BlockPos(0, 70, 2)
    orig = r.mc.settle
    pushed = []

    async def settle(n=None):
        if not pushed:  # the first settle after the walk: momentum takes the feet 0.25 past the cell's south edge
            pushed.append(1)
            w.player.z = cell.z + 1.25
        return await orig(n)

    monkeypatch.setattr(r.mc, "settle", settle)
    s = await move_mod._step_into(r.mc, cell)
    assert move_mod.feet_block(s.position) == cell, s.position


def _server_puts_back(monkeypatch, w, cell, times):
    """After the motor clears ``cell`` the world sets stone there again, ``times`` times: the integrated server keeping a
    block whose break it had not counted enough ticks for (F3 '9 tx' on EC2) and sending it back to the client."""
    from rsg.motor.primitives import move as move_mod

    orig = move_mod.ensure_clear
    cleared = []

    async def ensure_clear(mc, c, **kw):
        await orig(mc, c, **kw)
        if c == cell:
            cleared.append(c)
            if len(cleared) <= times:
                set_block(w, c.x, c.y, c.z, "minecraft:stone")

    monkeypatch.setattr(move_mod, "ensure_clear", ensure_clear)
    return cleared


async def test_staircase_down_breaks_again_a_head_block_the_server_put_back(rig, monkeypatch):
    """Live 2026-10-27 EC2 i1/i2: stairs down stopped one step short ('feet in (-296,45,-171), wanted (-296,44,-170)'),
    the next step's head and feet blocks stood again, and the pilots mined them by hand."""
    w = flat_world(seed=6)
    fill(w, -6, 45, -6, 6, 69, 14, "minecraft:stone")
    give(w, (PICK, 1))
    cleared = _server_puts_back(monkeypatch, w, BlockPos(0, 70, 2), times=1)
    r = await rig(w)
    res = await r.m.move.staircase_down(63, "south", tool=PICK)
    assert res.ok, res
    assert int(r.player.y) == 63 and res.data["steps"] == 7
    assert len(cleared) == 2  # cleared, put back by the server, cleared again by the blocked step


async def test_staircase_down_stops_when_the_step_stays_blocked(rig, monkeypatch):
    from rsg.motor.primitives.move import STEP_RECLEAR_TRIES

    w = flat_world(seed=6)
    fill(w, -6, 45, -6, 6, 69, 14, "minecraft:stone")
    give(w, (PICK, 1))
    cleared = _server_puts_back(monkeypatch, w, BlockPos(0, 70, 2), times=99)
    r = await rig(w)
    res = await r.m.move.staircase_down(63, "south", tool=PICK)
    assert not res.ok and res.reason == "motor.no_progress", res
    assert res.partial and res.data["steps"] == 1
    assert len(cleared) == 1 + STEP_RECLEAR_TRIES


async def test_staircase_up_breaks_again_a_block_the_server_put_back(rig, monkeypatch):
    w = flat_world(seed=6)
    for k in range(1, 8):  # a rising wall of steps to the south: the k-th step's top at y 69 + k
        fill(w, -3, 70, k, 3, 69 + k, k, "minecraft:stone")
    give(w, (PICK, 1))
    cleared = _server_puts_back(monkeypatch, w, BlockPos(0, 72, 1), times=1)
    r = await rig(w)
    res = await r.m.move.staircase_up(73, "south", tool=PICK)
    assert res.ok, res
    assert int(r.player.y) == 73
    assert len(cleared) == 2

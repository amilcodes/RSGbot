"""retrace n= (rsg/commander/direct_skill.py): walk back along the spatial memory's trail of positions, facing each point
whatever the view was. Live 2026-10-19 RSG-2: in lava at the foot of its own staircase, "move back,jump" was relative to
a view just turned for the water bucket and walked deeper in."""
from __future__ import annotations

from types import SimpleNamespace

from rsg.commander.direct2_actions import LEAN_ACTIONS, parse_direct2
from rsg.commander.direct_skill import retrace_waypoints
from rsg.worldmodel.spatial import EXTRAS_KEY, SpatialMemory


def _answer(do: str, args: str = "") -> dict:
    return {"observation": "", "reasoning": "", "plan": "", "actions": [{"do": do, "args": args, "why": ""}], "notes": None, "summary": None}


def test_retrace_is_on_the_lean_menu_and_parses_n():
    ok = parse_direct2(_answer("retrace", "n=6"), actions=LEAN_ACTIONS)
    assert not ok.errors and ok.actions[0].do == "retrace" and ok.actions[0].args.get("n") == 6, (ok.errors, ok.actions)


def test_waypoints_run_back_along_the_trail_newest_first_and_stop_near_n_blocks():
    trail = [(0.0, 0.5, 70.0, z + 0.5) for z in range(0, 20, 2)]  # walked south from z 0.5 to 18.5
    here = SimpleNamespace(x=0.5, y=70.0, z=18.6)
    pts = retrace_waypoints(trail, here, 6.0)
    assert [p[2] for p in pts] == [16.5, 14.5, 12.5]  # the sample under the feet is skipped
    assert retrace_waypoints([], here, 6.0) == []


def _mem(points: list[tuple[float, float, float]]) -> SpatialMemory:
    mem = SpatialMemory()
    mem.dim = "overworld"
    mem.grid("overworld").trail.extend((float(i), x, y, z) for i, (x, y, z) in enumerate(points))
    return mem


async def _run(w, mem, n):
    from tests.commander.test_lean_control import _sim_direct

    h, reg = await _sim_direct(w)
    return await h.run_skill(reg.get("direct.prims"), {"actions": [{"do": "retrace", "n": n}], "hazard_gate": False}, tick_budget=2400, **{EXTRAS_KEY: mem})


async def test_retrace_walks_back_over_flat_ground_facing_away_in_the_sim():
    from rsg.bodies.sim.testkit import flat_world, place_player
    from rsg.core.outcome import OutcomeStatus

    w = flat_world(seed=5)
    place_player(w, 0.5, 70.0, 6.5, yaw=0.0, pitch=0.0)  # faces south, away from the way it came (north)
    out = await _run(w, _mem([(0.5, 70.0, 0.5), (0.5, 70.0, 2.5), (0.5, 70.0, 4.5), (0.5, 70.0, 6.5)]), 6)
    assert out.status is OutcomeStatus.SUCCEEDED, (out.reason, out.detail)
    assert abs(w.player.z - 0.5) < 0.9 and abs(w.player.x - 0.5) < 0.9, (w.player.x, w.player.z, out.detail)
    assert "retrace: 3 of 3" in (out.detail or ""), out.detail


async def test_retrace_climbs_back_up_a_step_it_came_down_in_the_sim():
    from rsg.bodies.sim.testkit import fill, flat_world, place_player
    from rsg.core.outcome import OutcomeStatus

    w = flat_world(seed=6)
    fill(w, -3, 70, -3, 3, 70, 1, "minecraft:stone")  # a platform one block up for z <= 1
    place_player(w, 0.5, 70.0, 5.5, yaw=0.0, pitch=0.0)
    out = await _run(w, _mem([(0.5, 71.0, 0.5), (0.5, 70.0, 2.5), (0.5, 70.0, 4.5)]), 6)
    assert out.status is OutcomeStatus.SUCCEEDED, (out.reason, out.detail)
    assert abs(w.player.y - 71.0) < 0.01 and w.player.z < 1.6, (w.player.y, w.player.z, out.detail)


async def test_retrace_does_not_walk_into_a_shaft_opened_across_its_trail_in_the_sim():
    """Live 2026-10-23 RSG-9-r13: retrace n=32 walked into a 20-block shaft the player's own stairs had opened across the
    old trail, onto magma (20 -> 1, dead). An ordinary retrace walks crouched and stops at the edge."""
    from rsg.bodies.sim.testkit import fill, flat_world, place_player
    from rsg.core.outcome import OutcomeStatus

    w = flat_world(seed=5)
    fill(w, -1, 50, 3, 1, 69, 3, "minecraft:air")  # a 3-wide shaft across the way back at z=3
    place_player(w, 0.5, 70.0, 6.5, yaw=0.0, pitch=0.0)
    out = await _run(w, _mem([(0.5, 70.0, 0.5), (0.5, 70.0, 2.5), (0.5, 70.0, 4.5), (0.5, 70.0, 6.5)]), 6)
    assert out.status is OutcomeStatus.SUCCEEDED, (out.reason, out.detail)
    assert abs(w.player.y - 70.0) < 0.01 and w.player.z > 3.0, (w.player.y, w.player.z, out.detail)
    assert "BLOCKED" in (out.detail or ""), out.detail


async def test_retrace_without_a_trail_says_so():
    from rsg.bodies.sim.testkit import flat_world, place_player
    from rsg.core.outcome import OutcomeStatus

    w = flat_world(seed=8)
    place_player(w, 0.5, 70.0, 0.5, yaw=0.0, pitch=0.0)
    out = await _run(w, _mem([]), 4)
    assert out.status is OutcomeStatus.FAILED and "no point of the trail" in (out.detail or ""), (out.reason, out.detail)


def test_a_wait_can_last_a_night_but_not_longer():
    """The user 2026-10-19: a "let this much time pass" action for a completely safe spot (a bed, or walled in)."""
    assert not parse_direct2(_answer("wait_ticks", "ticks=12000"), actions=LEAN_ACTIONS).errors
    assert parse_direct2(_answer("wait_ticks", "ticks=12001"), actions=LEAN_ACTIONS).errors


async def test_a_long_wait_runs_its_ticks_in_game_second_reads_in_the_sim():
    from rsg.bodies.sim.testkit import flat_world, place_player
    from rsg.core.outcome import OutcomeStatus
    from tests.commander.test_lean_control import _sim_direct

    w = flat_world(seed=9)
    place_player(w, 0.5, 70.0, 0.5, yaw=0.0, pitch=0.0)
    h, reg = await _sim_direct(w)
    t0 = w.tick
    out = await h.run_skill(reg.get("direct.prims"), {"actions": [{"do": "wait_ticks", "ticks": 3000}], "hazard_gate": False}, tick_budget=12000)
    assert out.status is OutcomeStatus.SUCCEEDED, (out.reason, out.detail)
    assert 3000 <= w.tick - t0 < 3100, w.tick - t0


async def test_plants_in_a_dip_are_ground_one_block_down_not_a_side_face():
    """Live 2026-10-20 RSG-6 (probe trace): short grass at foot level in a one-block dip read as a side face, and a walk on
    grassland stopped as DROP AHEAD with the ground continuing."""
    from rsg.commander.direct_skill import DirectPrims

    pos = SimpleNamespace(x=-65.603, y=65.0, z=-137.449)
    reads = {  # pitch -> (targeted block, id), from the trace (lvl 64)
        69.7: ((-67, 63, -138), "minecraft:grass_block"), 49.2: ((-67, 64, -139), "minecraft:grass_block"),
        35.2: ((-67, 65, -139), "minecraft:grass"), 26.8: ((-71, 64, -140), "minecraft:grass"),
        21.6: ((-72, 64, -140), "minecraft:grass"), 17.9: ((-73, 64, -141), "minecraft:grass_block"),
        15.4: ((-74, 64, -141), "minecraft:grass_block"),
    }

    class Mc:
        sneak_held = False

    async def probe_look(self, ctx, mc, yaw, pitch, s=None):
        tb, bid = reads[pitch]
        return SimpleNamespace(facing=SimpleNamespace(yaw=yaw, pitch=pitch), position=pos, targeted_block=SimpleNamespace(x=tb[0], y=tb[1], z=tb[2]),
                               targeted_block_id=bid, targeted_fluid=lambda: None)

    dp = DirectPrims.__new__(DirectPrims)
    dp._probe_look = probe_look.__get__(dp)
    near, lava, wall = await dp._near_ground(None, Mc(), 118.1, 65.0, SimpleNamespace())
    assert lava is None and near is not None and near >= 2.0, (near, lava, wall)


async def test_a_response_to_being_hurt_still_stops_when_it_keeps_losing_health():
    """Live 2026-10-20 FortF-5: 'move; use ticks=100' decided right after a hit ran on through two blazes' melee, 16 -> 7."""
    from rsg.commander.direct_skill import hurt

    released: list[bool] = []
    mc = SimpleNamespace(release=lambda: _note(released))
    call = SimpleNamespace(call_id="c", skill="direct.prims")
    ctx = SimpleNamespace(call=call)
    hp = {"ref": 16.0, "start": 16.0}
    s = lambda h: SimpleNamespace(health=h, hud=None)  # noqa: E731
    assert await hurt(ctx, mc, s(13.0), hp, "use", stop=False) is None  # 3 lost: the response goes on
    out = await hurt(ctx, mc, s(9.0), hp, "use", stop=False)  # 7 lost: stopped
    assert out is not None and "still losing health" in out.detail and released


async def _note(lst: list[bool]) -> None:
    lst.append(True)


async def test_a_held_attack_that_opens_onto_lava_seals_it_and_hands_back_in_the_sim():
    """Live 2026-10-21 RSG-9: "attack ticks=10" on the head block in front of the player let a pocket of Nether lava
    pour down on it (dead in under 2 s). A held attack that opens a cell at or above the feet now stops after that
    block, and lava behind it is sealed as mine_target seals it."""
    from rsg.bodies.sim.testkit import fill, flat_world, give, place_player, set_block
    from rsg.core.units import Dimension
    from tests.commander.test_lean_control import _sim_direct

    w = flat_world(seed=31, dim=Dimension.NETHER, floor="minecraft:netherrack")
    fill(w, -3, 70, 1, 3, 73, 4, "minecraft:netherrack")
    set_block(w, 0, 71, 2, "minecraft:lava")  # behind the head block (0, 71, 1)
    give(w, ("minecraft:iron_pickaxe", 1), ("minecraft:cobblestone", 16))
    place_player(w, 0.5, 70.0, 0.5, yaw=0.0, pitch=0.0)  # facing south at the head block
    h, reg = await _sim_direct(w)
    out = await h.run_skill(reg.get("direct.prims"), {"actions": [{"do": "attack", "ticks": 60}], "hazard_gate": False}, tick_budget=600)
    assert "LAVA" in (out.detail or ""), (out.status, out.reason, out.detail)
    assert w.block_name(w.player.dim, 0, 71, 1) not in ("minecraft:air", "minecraft:lava"), w.block_name(w.player.dim, 0, 71, 1)
    assert w.player.health == 20


def test_a_retrace_from_where_the_last_ended_continues_back_instead_of_reversing_it():
    """Live 2026-10-29 EC2 i1: a retrace climbed the stairs out of a lava flow; the next retrace followed the first one's
    own trail points straight back down into the lava (15 -> 7, dead)."""
    from rsg.commander.direct_skill import retrace_base

    down = [(float(i), 0.5, 80.0 - i, i + 0.5) for i in range(6)]  # a staircase down south: z 0.5..5.5, y 80..75 (lava at the foot)
    up = [(6.0 + k, 0.5, 75.0 + k, 5.5 - k) for k in (1, 2, 3)]  # the first retrace's own points, back up to z 2.5
    trail = down + up
    here = SimpleNamespace(x=0.5, y=78.0, z=2.6)
    plain, _ = retrace_base(trail, 0, here, None)
    assert [p[2] for p in retrace_waypoints(plain, here, 3.0)][:1] == [3.5]  # the old behaviour: back down toward the lava
    chained, floor = retrace_base(trail, 0, here, (0, len(down), (0.5, 78.0, 2.5)))
    assert floor == len(down) and [p[2] for p in retrace_waypoints(chained, here, 3.0)] == [1.5, 0.5]  # on up the stairs
    elsewhere = SimpleNamespace(x=0.5, y=78.0, z=40.0)  # walked off since: an ordinary retrace again
    assert retrace_base(trail, 0, elsewhere, (0, len(down), (0.5, 78.0, 2.5)))[1] == len(trail)


async def test_retrace_stops_when_a_step_drops_it_below_the_trail_in_the_sim():
    """Live 2026-10-30 EC2 i2: it dug stairs down under its own y93 tunnel, then retraced: up the stairs, it counted the
    top point reached from the step below (within 1.2 vertically) and jumped toward the next point, the old tunnel above
    the stairs, whose floor the stairs had dug away. The jump (it beats the crouch's edge clamp) landed a step lower, and
    so on down the stairs and off their foot into an opening: 59 blocks into the lava sea, dead. A step that ends lower
    than where it began and than its trail point stops the retrace."""
    from rsg.bodies.sim.testkit import fill, flat_world, place_player
    from rsg.core.outcome import OutcomeStatus

    w = flat_world(seed=5)
    fill(w, -1, 69, 3, 1, 71, 3, "minecraft:air")  # step 1: stand at y69 (floor y68) at z=3
    fill(w, -1, 68, 4, 1, 71, 4, "minecraft:air")  # step 2: y68 at z=4
    fill(w, -1, 67, 5, 1, 71, 5, "minecraft:air")  # step 3: y67 at z=5
    fill(w, -1, 40, 6, 1, 71, 8, "minecraft:air")  # the opening past the foot of the stairs
    place_player(w, 0.5, 67.0, 5.5, yaw=0.0, pitch=0.0)
    trail = [(0.5, 70.0, 0.5), (0.5, 70.0, 2.9), (0.5, 70.0, 4.5), (0.5, 70.0, 6.5), (0.5, 70.0, 4.5), (0.5, 70.0, 2.9),
             (0.5, 69.0, 3.5), (0.5, 68.0, 4.5), (0.5, 67.0, 5.5)]  # the old corridor, back, then the stairs down
    out = await _run(w, _mem(trail), 14)
    assert out.status is OutcomeStatus.SUCCEEDED, (out.reason, out.detail)
    assert w.player.y >= 66.9, (w.player.y, w.player.z, out.detail)
    # since 2026-11-16 the look before a jump stops it before the step; the after-the-fact stop stays as the backstop
    assert "below the trail" in (out.detail or "") or "before the step" in (out.detail or ""), out.detail


async def test_retrace_looks_before_a_jump_toward_a_higher_point_over_opened_ground_in_the_sim():
    """Live 2026-11-11 i2 (r19, the 2-rod kit): a tunnel west had just opened the floor beside the player; retrace n=3
    faced the trail's next point, two blocks up its own stairs, and jumped (a jump beats the crouch's edge clamp) into
    the opening: 20 blocks down into the Nether's lava sea, the kit lost. The after-the-fact stop (below the trail) came
    too late. A step that jumps, or walks standing, looks at the ground ahead first and stops on a drop."""
    from rsg.bodies.sim.testkit import fill, flat_world, place_player
    from rsg.core.outcome import OutcomeStatus

    w = flat_world(seed=5)
    fill(w, -1, 70, -2, 1, 70, 3, "minecraft:stone")  # the stairs' step: stand at y71 for z <= 3
    fill(w, -1, 40, 4, 1, 69, 5, "minecraft:air")  # the floor between, opened into a shaft (z 4-5)
    place_player(w, 0.5, 70.0, 6.5, yaw=0.0, pitch=0.0)
    trail = [(0.5, 71.0, 0.5), (0.5, 71.0, 2.5), (0.5, 70.0, 6.5)]
    out = await _run(w, _mem(trail), 6)
    assert out.status is OutcomeStatus.SUCCEEDED, (out.reason, out.detail)
    assert w.player.y >= 69.9, (w.player.y, w.player.z, out.detail)
    assert "DROP" in (out.detail or ""), out.detail

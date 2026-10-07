"""Walking down ledges (live S1 2026-10-07, attempt 162022, a snowy peak at y 110).

The walk refused every drop deeper than 2 blocks (``motor.drop_ahead``: ``walk_max_step_down`` was 2)
and the mountain could not be descended for 13 minutes. In 1.16 fall damage is ``ceil(distance - 3)``:

* a 3-block drop is free: always walked off;
* 4-5 blocks cost 1-2 HP: walked off when the walk starts with at least 16 health and the F3 probe
  reached the landing with nothing fluid on it;
* deeper drops, lower health and a landing in water stay refused.

Simulator with vanilla walking inertia and the pixel body's view-limited hazard reading (drops are only
known from the F3 floor probe, as live).
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_hazard_coverage import view_limited  # noqa: E402

from rsg.bodies.sim.testkit import fill, flat_world, place_player  # noqa: E402

FLOOR = 70  # flat_world: feet at y 70 on the arena floor
REFUSED = ("motor.drop_ahead", "motor.blocked")


def plateau(h: int, *, landing: str | None = None):
    """The player on a 7x7 plateau ``h`` blocks above the arena floor; the walk goes south (+z) off its edge."""
    w = flat_world(seed=21, half=30, walk_inertia=True)
    fill(w, -3, FLOOR, -3, 3, FLOOR + h - 1, 3, "minecraft:stone")
    if landing is not None:
        fill(w, -3, FLOOR - 1, 4, 3, FLOOR - 1, 9, landing)
    place_player(w, 0.5, float(FLOOR + h), 0.5, yaw=0.0, pitch=30.0)
    return w


async def walk_off(rig, h: int, health: float, landing: str | None = None):
    w = plateau(h, landing=landing)
    w.player.health = health
    r = await rig(w)
    view_limited(r)
    res = await r.m.move.walk_to((0.5, 7.5), 0.6)
    return res, w


@pytest.mark.parametrize("h", [3])
async def test_a_three_block_ledge_is_always_walked_off(rig, h):
    res, w = await walk_off(rig, h, 8.0)
    assert res.ok, res
    assert w.player.y == pytest.approx(FLOOR) and w.player.health >= 8.0  # no damage (it may regenerate)


@pytest.mark.parametrize("h", [4, 5])
async def test_a_healthy_player_drops_four_or_five_blocks_onto_a_confirmed_landing(rig, h):
    res, w = await walk_off(rig, h, 20.0)
    assert res.ok, res
    assert w.player.y == pytest.approx(FLOOR)
    assert w.player.health >= 18.0  # at most 2 HP


async def test_low_health_keeps_the_four_block_ledge_refused(rig):
    res, w = await walk_off(rig, 4, 12.0)
    assert not res.ok and res.reason in REFUSED, res  # stopped at the edge (refused, or sneaking on the rim)
    assert w.player.y == pytest.approx(FLOOR + 4)


async def test_a_six_block_drop_is_refused_even_at_full_health(rig):
    res, w = await walk_off(rig, 6, 20.0)
    assert not res.ok and res.reason in REFUSED, res
    assert w.player.y == pytest.approx(FLOOR + 6)


async def test_a_deep_landing_in_water_is_not_a_confirmed_floor(rig):
    """Water on the landing: the probe's fluid line names water, not an empty floor top."""
    res, w = await walk_off(rig, 5, 20.0, landing="minecraft:water")
    assert not res.ok and w.player.y >= FLOOR + 5 - 1e-6, res


async def test_a_hazard_channel_depth_alone_is_no_landing(rig):
    """The simulator's complete hazard reading caps a drop's depth at 5 blocks: a 9-block drop reads
    "5". Only the F3 probe's fluid-free floor makes a deeper landing (found by the Nether corpse-run
    test: the player walked into a hole to the lava sea)."""
    w = plateau(9)
    w.player.health = 20.0
    r = await rig(w)  # the complete (simulator) hazard reading, no view-limited rewrite
    res = await r.m.move.walk_to((0.5, 7.5), 0.6)
    assert not res.ok and res.reason in REFUSED, res
    assert w.player.y == pytest.approx(FLOOR + 9)


@pytest.mark.parametrize("h,health,pit", [(5, 20.0, 6), (3, 20.0, 6), (3, 8.0, 4)])
async def test_the_landing_is_checked_where_the_fall_carries_the_player(rig, h, health, pit):
    """A walk off an edge keeps the walking speed in the air (~0.22 b/t): a 3-block drop lands ~2 blocks
    past the edge, a 5-block one ~2.6. Adversarial review 2026-10-07: with only the column under the edge
    confirmed, a pit two blocks out took the player 11 blocks down (8 HP; 9 blocks and 6 HP from a
    3-block ledge). The columns the fall can land on must be F3-confirmed within the limits too."""
    from rsg.motor.hazards import fall_carry_blocks

    assert 2.0 <= fall_carry_blocks(3) <= 2.5 and 2.5 <= fall_carry_blocks(5) <= 3.0
    w = plateau(h)
    fill(w, -3, FLOOR - pit, 5, 3, FLOOR - 1, 7, "minecraft:air")  # a pit from 1 to 3 blocks past the edge
    w.player.health = health
    r = await rig(w)
    view_limited(r)
    res = await r.m.move.walk_to((0.5, 12.5), 0.6)
    assert not res.ok and res.reason in REFUSED, res
    assert w.player.y == pytest.approx(FLOOR + h)  # still on the plateau, never in the pit

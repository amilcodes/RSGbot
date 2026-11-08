"""Vanilla 1.16 blockBreakingCooldown in the simulator: after a block breaks under a held attack, 5 ticks pass before
the block behind it is dug. Without it a 2-tick netherrack break under a 4-tick poll broke the next block too, which
the real client never does (the staircase test for the 2026-11-07 i2 lava breach dug the wrong cells)."""

from rsg.bodies.sim.actions import BREAK_COOLDOWN_TICKS
from rsg.bodies.sim.testkit import fill, flat_world, give, place_player
from rsg.core.units import Dimension


def _held_breaks(ticks: int) -> list[str]:
    w = flat_world(seed=31, dim=Dimension.NETHER, floor="minecraft:netherrack")
    fill(w, -3, 70, -6, 3, 73, -1, "minecraft:netherrack")
    give(w, ("minecraft:iron_pickaxe", 1))
    place_player(w, 0.5, 70.0, 0.5, yaw=180.0, pitch=0.0)  # facing north at (0, 71, -1), (0, 71, -2) behind it
    w.press_attack()
    for _ in range(ticks):
        w.step()
    w.release_attack()
    return [w.block_name(w.player.dim, 0, 71, z) for z in (-1, -2)]


def test_a_held_attack_waits_before_the_block_behind():
    assert BREAK_COOLDOWN_TICKS == 5
    # iron on netherrack: 2 ticks a block; 4 ticks of hold break the first only
    assert _held_breaks(4) == ["minecraft:air", "minecraft:netherrack"]
    # the first at 2, then 5 idle, then 2 more: the second is gone by tick 9
    assert _held_breaks(10) == ["minecraft:air", "minecraft:air"]

"""Helpers for building hand-made test worlds (offline tests of any module).

    w = flat_world(seed=1)                     # stone arena at y 70, no spawning
    place_player(w, 0.5, 70, 0.5, yaw=0)
    give(w, ("minecraft:stone_axe", 1), ("minecraft:cobblestone", 32))
    fill(w, -1, 70, 3, 1, 71, 3, "minecraft:stone")
    run_until(w, lambda: w.player.health < 20, 200)
"""

from typing import Any, Callable

from rsg.core.units import Dimension

from .inventory import SimStack
from .scenarios import _arena, _bed, _chest, _fill, _give, _place, _set, _wear
from .world import SimConfig, SimWorld

__all__ = ["bed", "chest", "fill", "flat_world", "give", "place_player", "run_until", "set_block", "wear"]


def flat_world(
    seed: int = 0,
    *,
    dim: Dimension = Dimension.OVERWORLD,
    floor_y: int = 70,
    half: int = 24,
    floor: str = "minecraft:stone",
    clear: int = 12,
    day_time: int = 6000,
    **config: Any,
) -> SimWorld:
    """A world with a flat arena around (0, 0) and the player standing at its centre."""
    cfg = SimConfig(seed=seed, natural_spawning=config.pop("natural_spawning", False), passive_mobs=config.pop("passive_mobs", False), **config)
    w = SimWorld(cfg)
    _arena(w, dim, 0, 0, half, floor_y, floor, clear=clear)
    w.day_time = day_time
    _place(w, dim, 0.5, float(floor_y), 0.5)
    return w


def place_player(w: SimWorld, x: float, y: float, z: float, *, yaw: float = 0.0, pitch: float = 0.0, dim: Dimension | None = None) -> None:
    _place(w, dim or w.player.dim, x, y, z, yaw, pitch)


def set_block(w: SimWorld, x: int, y: int, z: int, name: str, *, dim: Dimension | None = None, meta: int = 0) -> None:
    _set(w, dim or w.player.dim, x, y, z, name, meta)


def fill(w: SimWorld, x0: int, y0: int, z0: int, x1: int, y1: int, z1: int, name: str, *, dim: Dimension | None = None) -> None:
    _fill(w, dim or w.player.dim, x0, y0, z0, x1, y1, z1, name)


def give(w: SimWorld, *items: tuple[str, int] | tuple[str, int, str | None]) -> None:
    _give(w, list(items))


def wear(w: SimWorld, item: str) -> None:
    _wear(w, item)


def bed(w: SimWorld, x: int, y: int, z: int, facing: int = 0, *, dim: Dimension | None = None) -> tuple[int, int, int]:
    return _bed(w, dim or w.player.dim, x, y, z, facing)


def chest(w: SimWorld, x: int, y: int, z: int, stacks: list[SimStack], *, dim: Dimension | None = None) -> None:
    _chest(w, dim or w.player.dim, x, y, z, stacks)


def run_until(w: SimWorld, pred: Callable[[], bool], max_ticks: int) -> int:
    """Step until ``pred()`` holds (checked after each tick). Returns ticks run (-1 if never)."""
    for i in range(max_ticks):
        w.step()
        if pred():
            return i + 1
    return -1

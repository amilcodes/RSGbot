"""Shared procedure fragments and evaluation helpers for the fact scenarios."""

from __future__ import annotations

import math
from typing import Any, Callable, Iterable, Sequence

from rsg.core.knowledge import FactBase
from rsg.core.units import Dimension, Vec3, facing_to

from ..results import Sample, ScenarioRun, numbers, samples_of
from ..stats import round_to, spread
from .base import ScenarioContext

DAMAGE_LAB_RULES: tuple[tuple[str, bool], ...] = (
    ("naturalRegeneration", False),
    ("doMobSpawning", False),
    ("doDaylightCycle", False),
    ("doWeatherCycle", False),
    ("doFireTick", False),
    ("mobGriefing", False),
    ("doImmediateRespawn", True),
)
"""Rules that keep a damage measurement clean: no regeneration, no stray mobs, no fire spread."""

HP_STEP = 0.5
"""Health is stored in half-points; measured damage is reported to this resolution."""


async def damage_lab(
    ctx: ScenarioContext,
    *,
    origin: Sequence[int],
    dimension: Dimension | None = None,
    difficulty: str = "easy",
    extra_hp: float | None = None,
    radius: int = 12,
    floor: str = "stone",
) -> tuple[int, int, int]:
    """Clean arena for damage measurements; returns the subject's standing block (x, y, z)."""
    lab = ctx.lab
    await lab.set_difficulty(difficulty)
    for rule, value in DAMAGE_LAB_RULES:
        await lab.set_gamerule(rule, value)
    await lab.set_time(6000)
    x, y, z = (int(v) for v in origin)
    await lab.platform(x, y - 1, z, radius, floor, clear_height=8, dimension=dimension)
    await lab.prepare_subject(max_health=extra_hp)
    await lab.teleport(x + 0.5, y, z + 0.5, dimension=dimension)
    await lab.reset_damage_stat()
    return x, y, z


async def look_at(ctx: ScenarioContext, target: Sequence[float]) -> None:
    """Turn the subject's camera toward a world point (F3 convention, from the eye)."""
    px, py, pz = await ctx.lab.position()
    eye = Vec3(px, py + ctx.fact_num("player.eye_height"), pz)
    f = facing_to(eye, Vec3(float(target[0]), float(target[1]), float(target[2])))
    await ctx.lab.look(f.yaw, f.pitch)


class DeathWatch:
    """Detects a subject death across a measurement (``doImmediateRespawn`` hides it in the health reading).

    With immediate respawn a death reads as ``before - respawn_health``; such a sample must never
    become a damage measurement. ``await DeathWatch.start(lab)`` before, ``await w.died()`` after:
    ``True`` on a death, and also ``True`` when the statistic cannot be read (fail closed).
    """

    def __init__(self, lab: Any, before: int | None) -> None:
        self.lab = lab
        self.before = before

    @classmethod
    async def start(cls, lab: Any) -> "DeathWatch":
        return cls(lab, await lab.death_count_or_none())

    async def died(self) -> bool:
        now = await self.lab.death_count_or_none()
        return self.before is None or now is None or now > self.before


def damage_outcome(measured: dict[str, Any], *, missing: str = "error") -> str:
    """Sample outcome of a damage reading: ``invalid`` after a death, ``missing`` without a hit."""
    if measured.get("died"):
        return "invalid"
    return "ok" if measured.get("damage") is not None else missing


async def measure_damage(ctx: ScenarioContext, *, timeout_ticks: int, settle_ticks: int = 2) -> dict[str, Any]:
    """Wait for the subject's first health drop; ``damage`` is that drop (``None`` on a miss).

    ``died`` is ``True`` when the subject died during the measurement (the sample is invalid).
    """
    lab = ctx.lab
    watch = await DeathWatch.start(lab)
    before = await lab.health()
    hit = await lab.wait_health_drop(before, timeout_ticks=timeout_ticks)
    if hit is None:
        return {"damage": None, "first_hit_damage": None, "ticks_to_hit": None, "health_before": before, "died": await watch.died()}
    lost, ticks = hit
    await lab.wait_ticks(settle_ticks)
    after = await lab.health()
    return {"damage": round(before - after, 3), "first_hit_damage": round(lost, 3), "ticks_to_hit": ticks, "health_before": before, "died": await watch.died()}


def distance3(a: Sequence[float], b: Sequence[float]) -> float:
    return math.dist([float(v) for v in a[:3]], [float(v) for v in b[:3]])


# --- evaluation ----------------------------------------------------------------------------------------------------


def half(x: float) -> float:
    return round_to(x, HP_STEP)


def half_up(x: float) -> float:
    """Round up to the next half point (a worst-case budget is never rounded down)."""
    return math.ceil(x / HP_STEP - 1e-9) * HP_STEP


def half_down(x: float) -> float:
    """Round down to a half point (a benefit is never rounded up)."""
    return math.floor(x / HP_STEP + 1e-9) * HP_STEP


def consistent(values: Sequence[float], tol: float) -> bool:
    s = spread(values)
    return s is not None and s <= tol + 1e-9


def bool_values(samples: Iterable[Sample], key: str) -> list[bool]:
    return [bool(s.measured[key]) for s in samples if isinstance(s.measured.get(key), bool)]


def unanimous(values: Sequence[bool]) -> bool | None:
    if not values:
        return None
    if all(values):
        return True
    if not any(values):
        return False
    return None


def ok(runs: Sequence[ScenarioRun], where: Callable[[Sample], bool] | None = None, **params: Any) -> list[Sample]:
    """``ok`` samples of completed runs matching ``params`` (and ``where``)."""
    return samples_of(runs, where, **params)


def nums(samples: Iterable[Sample], key: str, *alt: str) -> list[float]:
    return numbers(samples, key, *alt)


def candidates(facts: FactBase, fact_id: str) -> list[Any]:
    f = facts.get(fact_id)
    return list(f.candidates) if f.candidates else [f.value]


def world_keys(runs: Sequence[ScenarioRun], samples: Iterable[Sample] = ()) -> set[str]:
    """Distinct worlds.

    Samples that name their world (``params.world`` / ``world_seed`` / ``seed``, as in multi-world
    runs) are counted by that name; otherwise each completed run is one world, keyed by its seed
    when known and its run id when not.
    """
    named: set[str] = set()
    for s in samples:
        w = s.params.get("world", s.params.get("world_seed", s.params.get("seed")))
        if w is not None:
            named.add(str(w))
    if named:
        return named
    return {str(r.world.seed) if r.world.seed is not None else r.run_id for r in runs if r.status == "completed"}

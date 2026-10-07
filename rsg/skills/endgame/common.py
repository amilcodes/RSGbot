"""Small shared helpers of the endgame skills: positions, dimensions, coordinate proposals,
inventory counts, the throw log in the coordinate book, eating and detections.

Everything reads perception through the motor's :class:`~rsg.motor.sense.Snapshot` (fresh
captures) or the run's ledgers through the latest view; nothing is assumed.
"""

from __future__ import annotations

import math
from typing import Any, Iterable

from rsg.core.evidence import Evidence
from rsg.core.ledger import CoordEntry, CoordKind
from rsg.core.observation import Detection, ObsChannel
from rsg.core.units import Dimension, Vec3
from rsg.motor.context import F3, HUD
from rsg.motor.reflexes.skills import estimate_position
from rsg.motor.sense import Snapshot
from rsg.skills.survival.common import read_inventory

from .base import EndgameRun, SkillFailure
from .memory import memory_for
from .signals import entries

ENDER_EYE = "minecraft:ender_eye"
ENDER_PEARL = "minecraft:ender_pearl"
BLAZE_ROD = "minecraft:blaze_rod"
BLAZE_POWDER = "minecraft:blaze_powder"
WATER_BUCKET = "minecraft:water_bucket"
BUCKET = "minecraft:bucket"
BOW = "minecraft:bow"
ARROW = "minecraft:arrow"
SNOWBALL = "minecraft:snowball"
OBSIDIAN = "minecraft:obsidian"
PICKAXES = ("minecraft:netherite_pickaxe", "minecraft:diamond_pickaxe", "minecraft:iron_pickaxe", "minecraft:stone_pickaxe", "minecraft:golden_pickaxe", "minecraft:wooden_pickaxe")
AXES = ("minecraft:netherite_axe", "minecraft:diamond_axe", "minecraft:iron_axe", "minecraft:stone_axe", "minecraft:golden_axe", "minecraft:wooden_axe")


async def position(run: EndgameRun, *need: ObsChannel) -> tuple[Snapshot, Vec3]:
    """A fresh capture with a known F3 position (fail closed otherwise)."""
    s = await run.snap(F3, *need)
    if s.position is None:
        raise SkillFailure("motor.f3_unreadable", "position unknown", partial=bool(run.evidence))
    return s, s.position


async def require_dimension(run: EndgameRun, *dims: Dimension) -> Snapshot:
    """Fail with ``endgame.wrong_dimension`` unless F3 shows one of ``dims`` (unknown fails closed)."""
    s = await run.snap(F3)
    if s.dimension is None:
        raise SkillFailure("endgame.perception_unknown", "dimension unknown (F3)")
    if s.dimension not in dims:
        raise SkillFailure("endgame.wrong_dimension", f"in {s.dimension.value}; needs {', '.join(d.value for d in dims)}")
    return s


def propose(run: EndgameRun, snap: Snapshot, kind: CoordKind, pos: Vec3, attrs: dict[str, Any], *, confidence: float | None = None) -> str | None:
    """Propose a coordinate-book entry anchored on the snapshot's F3 reading (its provenance)."""
    r = snap.reading(F3)
    if not r.known or snap.dimension is None:
        return None
    conf = r.confidence if confidence is None else max(0.0, min(1.0, confidence))
    return run.ctx.coords.propose(kind, snap.dimension, pos, confidence=conf, provenance=r.provenance, stamp=r.stamp, proposer=run.name, attrs=attrs)


async def inventory_counts(run: EndgameRun) -> dict[str, int]:
    """Item counts (variants summed) from a full inventory read (INVENTORY_READ evidence)."""
    counts = await read_inventory(run)
    out: dict[str, int] = {}
    for (item, _variant), n in counts.items():
        out[item] = out.get(item, 0) + int(n)
    return out


def held_count(snap: Snapshot, item: str) -> int | None:
    return snap.hotbar_count(item, any_variant=True)


async def hotbar_or_inventory(run: EndgameRun, item: str) -> int:
    """Count of ``item``: the hotbar when it shows some, else a full inventory read."""
    s = await run.snap(HUD)
    n = held_count(s, item)
    if n:
        return n
    return (await inventory_counts(run)).get(item, 0)


def first_held(snap: Snapshot, items: Iterable[str]) -> str | None:
    for it in items:
        if snap.hotbar_index_of(it, any_variant=True) is not None:
            return it
    return None


async def first_owned(run: EndgameRun, items: Iterable[str]) -> str | None:
    """The first of ``items`` in the hotbar, else in a full inventory read."""
    s = await run.snap(HUD)
    items = tuple(items)
    hit = first_held(s, items)
    if hit is not None:
        return hit
    counts = await inventory_counts(run)
    return next((it for it in items if counts.get(it, 0) > 0), None)


def detection_position(run: EndgameRun, snap: Snapshot, d: Detection) -> Vec3 | None:
    return estimate_position(run.mc, snap, d)


def throw_entries(run: EndgameRun) -> list[CoordEntry]:
    """EYE_THROW entries of the coordinate book (accepted and our own proposals), oldest first."""
    es = entries(run.view, CoordKind.EYE_THROW, Dimension.OVERWORLD)
    return sorted(es, key=lambda e: (e.stamp.tick if e.stamp.tick is not None else -1, e.stamp.wall))


EXCLUDED_CHUNK_ATTR = "stronghold_excluded_chunk"


def excluded_chunks(run: EndgameRun) -> set[tuple[int, int]]:
    """Chunks dug to bedrock without stone bricks this run: the run memory, plus ``WAYPOINT``
    entries carrying ``stronghold_excluded_chunk`` (a later process still knows them)."""
    out = set(memory_for(run).excluded_chunks)
    for e in entries(run.view, CoordKind.WAYPOINT, Dimension.OVERWORLD):
        c = e.attrs.get(EXCLUDED_CHUNK_ATTR)
        if isinstance(c, (list, tuple)) and len(c) == 2:
            out.add((int(c[0]), int(c[1])))
    return out


def exclude_chunk(run: EndgameRun, snap: Snapshot, chunk: tuple[int, int]) -> None:
    """Record ``chunk`` as dug to bedrock without stone bricks (memory and the coordinate book)."""
    memory_for(run).excluded_chunks.add(chunk)
    off = run.efacts.eye_target_offset
    propose(run, snap, CoordKind.WAYPOINT, Vec3(chunk[0] * 16 + off[0], 0.0, chunk[1] * 16 + off[1]), {EXCLUDED_CHUNK_ATTR: [chunk[0], chunk[1]]})


def add_evidence(run: EndgameRun, *ev: Evidence | None) -> None:
    run.add_evidence(ev)


async def eat_if_needed(run: EndgameRun, *, below_hunger: int = 14, low_health: float | None = None) -> bool:
    """Eat (motor ``items.eat``) when hunger is at or below ``below_hunger`` or health at or below
    ``low_health``; returns True when something was eaten (HUD hunger rose)."""
    s = await run.snap(HUD)
    hunger, health = s.hunger, s.health
    if hunger is None:
        return False
    if hunger > below_hunger and not (low_health is not None and health is not None and health <= low_health and hunger < 20):
        return False
    r = await run.m.items.eat(until_hunger=20)
    run.keep(r)
    return r.ok


def horizontal(a: Vec3, b: Vec3) -> float:
    return math.hypot(a.x - b.x, a.z - b.z)


__all__ = [
    "ARROW",
    "AXES",
    "BLAZE_POWDER",
    "BLAZE_ROD",
    "BOW",
    "BUCKET",
    "ENDER_EYE",
    "ENDER_PEARL",
    "OBSIDIAN",
    "PICKAXES",
    "SNOWBALL",
    "WATER_BUCKET",
    "EXCLUDED_CHUNK_ATTR",
    "detection_position",
    "exclude_chunk",
    "excluded_chunks",
    "eat_if_needed",
    "first_held",
    "first_owned",
    "held_count",
    "horizontal",
    "hotbar_or_inventory",
    "inventory_counts",
    "position",
    "propose",
    "require_dimension",
    "throw_entries",
]

"""Micro-bench: small, oracle-scored tasks run in batches on the real client.

One *trial* is one live segment attempt (:class:`rsg.live.director.SegmentDirector`) built for a
micro-task: the oracle sets it up (a structureless spawn variant as the anchor, then a sampled
spot near it: teleport, cleared inventory plus the task kit, day, no hostile mobs, dropped items
removed), the real stack runs the task's skill on the PixelBody (pixels in, keys / mouse out,
pause tier) and the oracle alone scores it: success (the exit gate), IGT, wall time, falls of more
than 2 blocks, water / lava contact, damage by source, stuck events and model calls. Blocks the
trial changed around the spot are put back afterwards, so later trials see the same world.

    python -m rsg.live.bench run T1 --n 10 [--executor scripted|rocket] [--variant random|facing]
                                 [--version LABEL] [--fix-note TEXT] [--anchors 0,2,4] [--seed S]
                                 [--vision on|off] [--out DIR] [--operator-log FILE]
                                 [--background] [--mode validation|training] [--think-pause tick_freeze|menu]
    python -m rsg.live.bench report [--out DIR]
    python -m rsg.live.bench list
    rsg bench run|report|list ...       (``run`` dispatches through Terminal like ``rsg segment run``)

Evidence (``--out``, default ``<paths.live_dir>/bench``, i.e. ``../live/bench``): ``results.jsonl`` (one row per trial),
``dashboard.md`` (a table per task: version, executor, variant, n, success, median / p90 IGT,
falls, water contacts, damage, stuck, model calls), and ``trials/bench.<task>/<attempt>/`` (the
full segment evidence of every trial plus ``bench.json``: the spot, the restore and the score).

Executors:

* ``scripted``: the coded scheduler issues the task's skill (``overworld.gather`` ...) from the
  goal directive; no strategist; the vision spotter as configured (``--vision``).
* ``rocket``: ROCKET-3 (+ SAM 2) through ``policy_rocket.interact`` on the target under the
  crosshair (the ``facing`` variant puts it there): the part ROCKET-3 is good at.

Tasks are small on purpose: a part that is measured to work well becomes the pattern for the
others (``docs/modules/live.md``, "Micro-bench").
"""

from __future__ import annotations

import argparse
import asyncio
import dataclasses
import json
import math
import random
import statistics
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from rsg.core.knowledge import PhaseId

from .arena import OracleSample, PracticeArena
from .director import DirectorOptions, SegmentDirector
from .site import BOX_CELLS, box_tiles, restore_commands  # noqa: F401 - re-exported (tests, callers)
from .spec import ExitGate, GatePredicate, ScenarioSetup, SegmentGoal, SegmentSpec

Pos = tuple[int, int, int]
Blocks = Mapping[Pos, str]

LOG_IDS = tuple(f"minecraft:{w}_log" for w in ("oak", "birch", "spruce", "jungle", "acacia", "dark_oak"))
GROUND_IDS = frozenset(
    f"minecraft:{b}"
    for b in (
        "grass_block", "dirt", "coarse_dirt", "podzol", "mycelium", "stone", "andesite", "diorite", "granite",
        "sand", "red_sand", "sandstone", "gravel", "snow_block", "terracotta", "clay",
    )
)
PASSABLE_WORDS = ("grass", "fern", "flower", "dandelion", "poppy", "orchid", "allium", "bluet", "tulip", "daisy", "cornflower", "lily_of_the_valley", "sunflower", "lilac", "rose_bush", "peony", "dead_bush", "snow", "vine")
FLUID_IDS = frozenset({"minecraft:water", "minecraft:lava", "minecraft:bubble_column", "minecraft:seagrass", "minecraft:tall_seagrass", "minecraft:kelp", "minecraft:kelp_plant"})
HURTS_IDS = frozenset({"minecraft:sweet_berry_bush", "minecraft:cactus", "minecraft:magma_block", "minecraft:fire", "minecraft:campfire"})
HOSTILES = ("zombie", "skeleton", "creeper", "spider", "cave_spider", "enderman", "witch", "slime", "drowned", "husk", "stray", "phantom", "zombie_villager", "pillager")
EYE = 1.62


def _bench_modes() -> dict[str, tuple[Any, Any]]:
    from rsg.core.ruleset import ProcessRole, RunMode

    return {"validation": (RunMode.VALIDATION, ProcessRole.VALIDATOR), "training": (RunMode.TRAINING, ProcessRole.TRAINER)}


BENCH_MODES = _bench_modes()
"""``--mode``: the process ruleset of a bench batch. Never a ruleset mode: the oracle sets up and scores every trial."""


def passable(block_id: str | None) -> bool:
    """Air (absent from an oracle block listing) or a plant / snow layer the player walks through."""
    if block_id is None or block_id in ("minecraft:air", "minecraft:cave_air"):
        return True
    if block_id in FLUID_IDS or block_id in GROUND_IDS or block_id.endswith("_block"):
        return False
    name = block_id.split(":", 1)[-1]
    return any(w in name for w in PASSABLE_WORDS) and block_id not in HURTS_IDS


def solid(block_id: str | None) -> bool:
    return block_id is not None and not passable(block_id) and block_id not in FLUID_IDS


# --- spot geometry (pure functions over an oracle block listing: unit-tested) ----------------------------------


def blocks_from_listing(listing: Iterable[Mapping[str, Any]]) -> dict[Pos, str]:
    return {tuple(int(v) for v in b["pos"]): str(b["id"]) for b in listing}  # type: ignore[misc]


def standing_y(blocks: Blocks, x: int, z: int, y_hi: int, y_lo: int) -> int | None:
    """The highest feet height in [y_lo, y_hi] where the player can stand at column (x, z):
    solid ground below, feet and head passable."""
    for y in range(y_hi, y_lo - 1, -1):
        if solid(blocks.get((x, y - 1, z))) and passable(blocks.get((x, y, z))) and passable(blocks.get((x, y + 1, z))):
            return y
    return None


def spot_problem(blocks: Blocks, x: int, y: int, z: int, *, fluid_r: int = 3, drop_r: int = 2, max_drop: int = 2) -> str | None:
    """Why (x, y, z) is not a safe standing spot (None: safe). Ground must be ground (not leaves),
    no fluid or hurting block within ``fluid_r``, no drop of more than ``max_drop`` within ``drop_r``."""
    g = blocks.get((x, y - 1, z))
    if g not in GROUND_IDS:
        return f"ground {g}"
    if not (passable(blocks.get((x, y, z))) and passable(blocks.get((x, y + 1, z)))):
        return "no headroom"
    for dx in range(-fluid_r, fluid_r + 1):
        for dz in range(-fluid_r, fluid_r + 1):
            for dy in (-2, -1, 0, 1):
                b = blocks.get((x + dx, y + dy, z + dz))
                if b in FLUID_IDS:
                    return f"fluid {b} at {x + dx},{y + dy},{z + dz}"
                if b in HURTS_IDS and abs(dx) <= 1 and abs(dz) <= 1:
                    return f"hazard {b}"
    for dx in range(-drop_r, drop_r + 1):
        for dz in range(-drop_r, drop_r + 1):
            if dx == 0 and dz == 0:
                continue
            if not any(not passable(blocks.get((x + dx, yy, z + dz))) for yy in range(y - 1 - max_drop, y + 1)):
                return f"drop beside {x + dx},{z + dz}"
    return None


def trunk_bases(blocks: Blocks, *, min_height: int = 3) -> list[Pos]:
    """Bottom logs of natural trunks: a log on ground with at least ``min_height`` logs stacked."""
    out: list[Pos] = []
    for (x, y, z), b in blocks.items():
        if b not in LOG_IDS:
            continue
        if blocks.get((x, y - 1, z)) not in GROUND_IDS:
            continue
        h = 0
        while blocks.get((x, y + h, z)) in LOG_IDS:
            h += 1
        if h >= min_height:
            out.append((x, y, z))
    return sorted(out)


def facing(eye: tuple[float, float, float], target: tuple[float, float, float]) -> tuple[float, float]:
    """F3 yaw / pitch from ``eye`` to ``target`` (yaw 0 = south +Z, 90 = west -X; pitch + = down)."""
    dx, dy, dz = target[0] - eye[0], target[1] - eye[1], target[2] - eye[2]
    yaw = math.degrees(math.atan2(-dx, dz))
    pitch = -math.degrees(math.atan2(dy, math.hypot(dx, dz)))
    return round(yaw, 1), round(pitch, 1)


def line_of_sight(blocks: Blocks, eye: tuple[float, float, float], target: Pos, *, step: float = 0.1) -> bool:
    """The ray from ``eye`` to the centre of block ``target`` crosses only passable cells before it."""
    tx, ty, tz = target[0] + 0.5, target[1] + 0.5, target[2] + 0.5
    d = math.dist(eye, (tx, ty, tz))
    n = max(1, int(d / step))
    for i in range(1, n):
        f = i / n
        c = (math.floor(eye[0] + (tx - eye[0]) * f), math.floor(eye[1] + (ty - eye[1]) * f), math.floor(eye[2] + (tz - eye[2]) * f))
        if c == target:
            return True
        if not passable(blocks.get(c)):
            return False
    return True


@dataclass(frozen=True)
class Spot:
    """A sampled trial start: feet block (x, y, z), the view, the target and the box restored afterwards."""

    pos: Pos
    yaw: float
    pitch: float
    target: Pos | None = None
    box_min: Pos | None = None
    box_max: Pos | None = None
    note: str = ""

    def tp(self) -> str:
        return f"/tp @p {self.pos[0] + 0.5} {self.pos[1]} {self.pos[2] + 0.5} {self.yaw} {self.pitch}"

    def as_dict(self) -> dict[str, Any]:
        return {"pos": list(self.pos), "yaw": self.yaw, "pitch": self.pitch, "target": list(self.target) if self.target else None,
                "box": [list(self.box_min), list(self.box_max)] if self.box_min and self.box_max else None, "note": self.note}


def tree_spots(blocks: Blocks, base: Pos, *, dmin: float, dmax: float, need_sight: bool) -> list[tuple[Pos, float, float]]:
    """Safe standing spots ``dmin``-``dmax`` blocks (horizontal) from the trunk at ``base``, within
    one block of its height, with (yaw, pitch) facing the second log. ``need_sight``: the log is in
    plain view from the spot (no leaves or ground between)."""
    bx, by, bz = base
    aim = (bx, by + 1, bz)
    out: list[tuple[Pos, float, float]] = []
    r = int(math.ceil(dmax))
    for dx in range(-r, r + 1):
        for dz in range(-r, r + 1):
            d = math.hypot(dx, dz)
            if d < dmin or d > dmax:
                continue
            x, z = bx + dx, bz + dz
            y = standing_y(blocks, x, z, by + 1, by - 1)
            if y is None or spot_problem(blocks, x, y, z) is not None:
                continue
            eye = (x + 0.5, y + EYE, z + 0.5)
            if need_sight and not line_of_sight(blocks, eye, aim):
                continue
            yaw, pitch = facing(eye, (aim[0] + 0.5, aim[1] + 0.5, aim[2] + 0.5))
            out.append(((x, y, z), yaw, pitch))
    return out


def flat_spots(blocks: Blocks, center: Pos, *, radius: int, y_band: int = 6) -> list[Pos]:
    """Safe standing spots within ``radius`` of ``center`` (columns scanned from ``center.y + y_band`` down)."""
    cx, cy, cz = center
    out: list[Pos] = []
    for dx in range(-radius, radius + 1):
        for dz in range(-radius, radius + 1):
            x, z = cx + dx, cz + dz
            y = standing_y(blocks, x, z, cy + y_band, cy - y_band)
            if y is not None and spot_problem(blocks, x, y, z) is None:
                out.append((x, y, z))
    return out


def walk_line(blocks: Blocks, start: Pos, target_xz: tuple[int, int], *, y_band: int = 6, step: float = 0.5) -> dict[str, Any] | None:
    """The straight walk from ``start`` (feet block) to the column ``target_xz``: the standing height
    of every column the line crosses (each within one block up / two down of the previous), no
    fluid or hurting block within one column of it, and a safe target spot. Returns the target feet
    block and the terrain it crosses (steps up / down, plants on the line), or None."""
    sx, sy, sz = start
    tx, tz = target_xz
    d = math.hypot(tx - sx, tz - sz)
    n = max(1, int(math.ceil(d / step)))
    y = sy
    cols: list[tuple[int, int]] = []
    ups = downs = plants = 0
    for i in range(1, n + 1):
        f = i / n
        c = (math.floor(sx + 0.5 + (tx - sx) * f), math.floor(sz + 0.5 + (tz - sz) * f))
        if cols and cols[-1] == c:
            continue
        cols.append(c)
        ny = standing_y(blocks, c[0], c[1], y + 1, y - 2)
        if ny is None:
            return None
        for dx in (-1, 0, 1):
            for dz in (-1, 0, 1):
                for dy in (-2, -1, 0, 1):
                    b = blocks.get((c[0] + dx, ny + dy, c[1] + dz))
                    if b in FLUID_IDS or (b in HURTS_IDS and dx == 0 and dz == 0):
                        return None
        ups += ny > y
        downs += ny < y
        plants += blocks.get((c[0], ny, c[1])) not in (None, "minecraft:air") and passable(blocks.get((c[0], ny, c[1])))
        y = ny
    if spot_problem(blocks, tx, y, tz, fluid_r=2) is not None:
        return None
    return {"target": (tx, y, tz), "distance": round(d, 2), "step_ups": int(ups), "step_downs": int(downs), "plants": int(plants), "columns": len(cols)}


# restore_commands, box_tiles and BOX_CELLS moved to rsg.live.site (shared with the spawn-anchor site restore)


# --- scoring --------------------------------------------------------------------------------------------------------


@dataclass
class TrialScorer:
    """Oracle-only trial score: drops of more than ``fall_threshold`` blocks, water / lava contact,
    damage by source, deaths. Fed by the director's oracle samples and the mod's event stream;
    inactive until the trial starts (the setup teleport is not a fall)."""

    fall_threshold: float = 2.0
    active: bool = False
    falls: list[float] = field(default_factory=list)
    max_fall_distance: float = 0.0
    water_contacts: int = 0
    water_s: float = 0.0
    lava_contacts: int = 0
    damage: dict[str, float] = field(default_factory=dict)
    deaths: int = 0
    min_health: float | None = None
    min_air: int | None = None
    blocks_broken: int = 0
    step_ups: int = 0  # the feet rose by about one block between on-ground samples (a real step)
    step_downs: int = 0
    path_blocks: float = 0.0  # horizontal distance between samples
    _ground_y: float | None = None
    _last_xz: tuple[float, float] | None = None
    _in_water: bool = False
    _in_lava: bool = False
    _last_wall: float | None = None

    def on_sample(self, s: OracleSample) -> None:
        p = s.player
        if not self.active or s.error is not None or not p:
            return
        pos = p.get("pos") or [None, None, None]
        y = pos[1]
        on_ground = bool(p.get("on_ground"))
        in_water, in_lava = bool(p.get("in_water")), bool(p.get("in_lava"))
        fd = float(p.get("fall_distance") or 0.0)
        self.max_fall_distance = max(self.max_fall_distance, fd)
        if in_water and not self._in_water:
            self.water_contacts += 1
        if in_lava and not self._in_lava:
            self.lava_contacts += 1
        if in_water and self._in_water and self._last_wall is not None:
            self.water_s += max(0.0, s.wall - self._last_wall)
        self._in_water, self._in_lava, self._last_wall = in_water, in_lava, s.wall
        hp = p.get("health")
        if hp is not None:
            self.min_health = float(hp) if self.min_health is None else min(self.min_health, float(hp))
        air = p.get("air")
        if air is not None:
            self.min_air = int(air) if self.min_air is None else min(self.min_air, int(air))
        if y is None:
            return
        if pos[0] is not None and pos[2] is not None:
            if self._last_xz is not None:
                self.path_blocks += math.hypot(float(pos[0]) - self._last_xz[0], float(pos[2]) - self._last_xz[1])
            self._last_xz = (float(pos[0]), float(pos[2]))
        if in_water or in_lava:
            self._ground_y = None  # swimming is not falling
            return
        if on_ground:
            if self._ground_y is not None and self._ground_y - y > self.fall_threshold:
                self.falls.append(round(self._ground_y - y, 2))
            if self._ground_y is not None:
                rise = float(y) - self._ground_y
                if 0.5 <= rise <= 1.25:
                    self.step_ups += 1
                elif -2.0 <= rise <= -0.5:
                    self.step_downs += 1
            self._ground_y = float(y)

    def on_event(self, msg: Mapping[str, Any]) -> None:
        if not self.active:
            return
        ev, data = msg.get("event"), msg.get("data") or {}
        if ev == "damage":
            tgt = data.get("target") or {}
            if not tgt.get("is_player", True):
                return
            lost = float(data.get("health_lost") or 0.0)
            src = str(data.get("source") or "unknown")
            self.damage[src] = round(self.damage.get(src, 0.0) + lost, 2)
        elif ev == "death":
            self.deaths += 1
        elif ev == "block_broken":
            self.blocks_broken += 1

    def result(self) -> dict[str, Any]:
        return {
            "falls": len(self.falls),
            "fall_heights": self.falls,
            "max_fall_distance": round(self.max_fall_distance, 2),
            "water_contacts": self.water_contacts,
            "water_s": round(self.water_s, 2),
            "lava_contacts": self.lava_contacts,
            "damage": dict(self.damage),
            "damage_total": round(sum(self.damage.values()), 2),
            "deaths": self.deaths,
            "min_health": self.min_health,
            "min_air": self.min_air,
            "blocks_broken": self.blocks_broken,
            "oracle_step_ups": self.step_ups,
            "oracle_step_downs": self.step_downs,
            "oracle_path_blocks": round(self.path_blocks, 2),
        }


# --- tasks ----------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class BenchTask:
    id: str
    name: str
    title: str
    sampler: str  # "tree" | "flat"
    gate: ExitGate
    igt_budget_s: float
    skill: str
    params: dict[str, Any]
    kit: tuple[tuple[str, int], ...] = ()
    variants: tuple[str, ...] = ("random",)
    dmin: float = 3.0
    dmax: float = 8.0
    rocket: dict[str, Any] | None = None  # policy_rocket.interact params (target under the crosshair)
    notes: str = ""
    woods: tuple[str, ...] | None = None  # tree sampler: only trunks of these woods (e.g. ("oak", "birch")); None: any

    def retarget(self, spec: SegmentSpec, spot: "Spot") -> SegmentSpec:
        """The walk task's goal and exit gate name the sampled target (known only after setup)."""
        if self.sampler != "walk" or spot.target is None:
            return spec
        tx, ty, tz = spot.target
        x, z = tx + 0.5, tz + 0.5
        obj = {"kind": "skill", "target": self.skill, "params": {**dict(self.params), "x": x, "z": z}, "priority": 9}
        goal = SegmentGoal(objectives=(obj,), rationale=f"Micro-bench {self.id}: walk to ({x:.1f}, {z:.1f}).")
        gate = ExitGate(all_of=(GatePredicate(kind="near", pos=(x, float(ty), z), radius=1.0),), hold_s=self.gate.hold_s)
        return spec.model_copy(update={"goal": goal, "exit_gate": gate})

    def goal(self, executor: str) -> SegmentGoal:
        if executor == "rocket":
            if self.rocket is None:
                raise ValueError(f"task {self.id} has no rocket executor")
            obj = {"kind": "skill", "target": "policy_rocket.interact", "params": dict(self.rocket), "priority": 9}
        else:
            obj = {"kind": "skill", "target": self.skill, "params": dict(self.params), "priority": 9}
        return SegmentGoal(objectives=(obj,), rationale=f"Micro-bench {self.id}: {self.title}.")

    def spec(self, executor: str, anchor_variant: int) -> SegmentSpec:
        extra = {f"hotbar.{i}": (item, n) for i, (item, n) in enumerate(self.kit)}
        return SegmentSpec(
            id=f"bench.{self.id}",
            title=f"bench {self.id} {self.name}: {self.title}",
            setup=ScenarioSetup(scenario="spawn.structureless", variant=anchor_variant, post_commands=("/time set 1000",), settle_s=3.0),
            start_phase=PhaseId.OVERWORLD_KIT,
            declared_kit="none",
            declared_extra=extra,
            goal=self.goal(executor),
            exit_gate=self.gate,
            igt_budget_s=self.igt_budget_s,
            wall_budget_s=max(180.0, self.igt_budget_s * 5.0 + 60.0),
            knowledge_mode="none",
            notes=self.notes,
        )


_LOG_PATTERNS = ("minecraft:*_log",)
TASKS: dict[str, BenchTask] = {}


def _task(t: BenchTask) -> BenchTask:
    TASKS[t.id] = t
    return t


_task(BenchTask(
    id="T1", name="wood.one_log", title="one log from a tree 3-8 blocks away (empty inventory, daytime)",
    sampler="tree", gate=ExitGate(all_of=(GatePredicate(kind="inventory_min", items=("#logs",), count=1),)),
    igt_budget_s=120.0, skill="overworld.gather", params={"item": "minecraft:oak_log", "count": 1},
    variants=("random", "facing"),
    rocket={"interaction": "mine", "target_pixel": (0.5, 0.5), "coords": "fraction", "target_class": "tree_trunk", "blocks": _LOG_PATTERNS, "items": _LOG_PATTERNS, "count": 1},
    notes="random: random yaw, pitch 0 (find, approach, aim, break, collect); facing: the second log under the crosshair, in plain view.",
))
_task(BenchTask(
    id="T2", name="wood.four_logs", title="four logs (one tree) 3-8 blocks away",
    sampler="tree", gate=ExitGate(all_of=(GatePredicate(kind="inventory_min", items=("#logs",), count=4),)),
    igt_budget_s=240.0, skill="overworld.gather", params={"item": "minecraft:oak_log", "count": 4}, variants=("random", "facing"),
    rocket={"interaction": "mine", "target_pixel": (0.5, 0.5), "coords": "fraction", "target_class": "tree_trunk", "blocks": _LOG_PATTERNS, "items": _LOG_PATTERNS, "count": 4},
))
_task(BenchTask(
    id="T3", name="craft.wooden_pickaxe", title="a wooden pickaxe from 3 logs (planks, table, sticks, pickaxe)",
    sampler="flat", gate=ExitGate(all_of=(GatePredicate(kind="inventory_min", items=("minecraft:wooden_pickaxe",), count=1),)),
    igt_budget_s=120.0, skill="overworld.craft_kit", params={"items": {"minecraft:wooden_pickaxe": 1}, "gather": False},
    kit=(("minecraft:oak_log", 3),),
))
_task(BenchTask(
    id="T4", name="stone.three_cobble", title="three cobblestone with a wooden pickaxe (dig to stone if none is exposed)",
    sampler="flat", gate=ExitGate(all_of=(GatePredicate(kind="inventory_min", items=("minecraft:cobblestone",), count=3),)),
    igt_budget_s=180.0, skill="overworld.gather", params={"item": "minecraft:cobblestone", "count": 3},
    kit=(("minecraft:wooden_pickaxe", 1),),
))
_task(BenchTask(
    id="T5", name="craft.stone_tools", title="a stone pickaxe and a stone axe from cobblestone, sticks and a table",
    sampler="flat",
    gate=ExitGate(all_of=(GatePredicate(kind="inventory_min", items=("minecraft:stone_pickaxe",), count=1), GatePredicate(kind="inventory_min", items=("minecraft:stone_axe",), count=1))),
    igt_budget_s=120.0, skill="overworld.craft_kit", params={"items": {"minecraft:stone_pickaxe": 1, "minecraft:stone_axe": 1}, "gather": False},
    kit=(("minecraft:cobblestone", 6), ("minecraft:stick", 4), ("minecraft:crafting_table", 1)),
))

_task(BenchTask(
    id="W1", name="walk.mixed", title="walk 20-30 blocks over natural terrain to a coordinate (gait: speed, sneaks, jumps, stops)",
    sampler="walk", gate=ExitGate(all_of=(GatePredicate(kind="alive"),)),  # replaced by "near the sampled target" after setup
    igt_budget_s=60.0, skill="overworld.walk_to", params={"tol": 0.6}, dmin=20.0, dmax=30.0,
    notes="the oracle samples a straight, dry line over standing ground (steps of one block up or two down) from a safe spot; random start yaw",
))


def get_task(task_id: str) -> BenchTask:
    key = task_id.upper() if task_id.upper() in TASKS else task_id
    for t in TASKS.values():
        if key in (t.id, t.name):
            return t
    raise KeyError(f"unknown bench task {task_id!r}; known: {', '.join(f'{t.id} ({t.name})' for t in TASKS.values())}")


# --- the arena: setup on a sampled spot, restore afterwards -----------------------------------------------------------


class SetupFailed(RuntimeError):
    pass


class BenchArena(PracticeArena):
    """PracticeArena + the micro-task setup (sampled spot, kit, clean area) and the world restore.
    Director-only, like the arena it extends: nothing here reaches the agent."""

    def __init__(self, client: Any, *, task: BenchTask, variant: str, rng: random.Random, anchors: Sequence[int], scorer: TrialScorer, scenarios: Any | None = None) -> None:
        super().__init__(client, scenarios=scenarios)
        self.task, self.variant, self.rng, self.anchors, self.scorer = task, variant, rng, list(anchors), scorer
        self.spot: Spot | None = None
        self.snapshot: tuple[dict[Pos, str], dict[Pos, dict[str, str]]] | None = None
        self.restore: dict[str, Any] | None = None
        self.sampling: list[str] = []

    @classmethod
    def for_task(cls, ruleset: Any, **kw: Any) -> "BenchArena":
        from rsg.core.ruleset import Channel
        from rsg.practice import PracticeClientConfig, PracticeOracleClient

        from .arena import PRACTICE_GAME_DIR

        cfg = PracticeClientConfig.from_settings(None, game_dir=PRACTICE_GAME_DIR)
        tokens = [ruleset.require(Channel.MINEFLAYER_STATE_FULL), ruleset.require(Channel.COMMANDS)]
        client = PracticeOracleClient(*tokens, config=cfg)
        if ruleset.allows(Channel.SYNC_STEPPING):
            from rsg.practice.training import grant_tick_control

            grant_tick_control(ruleset, client)  # TRAINING: tick freeze for think / operator pauses (TrainingMode mints the token)
        return cls(client, **kw)

    async def connect(self) -> dict[str, Any]:
        out = await super().connect()
        try:
            self.client.add_listener("events", self.scorer.on_event)
            await self.client.subscribe(["events"], {"events": ["damage", "death", "block_broken"]}, queue=False)
        except Exception as exc:  # noqa: BLE001 - samples still score falls / water
            self.sampling.append(f"events not subscribed: {type(exc).__name__}: {exc}")
        return out

    async def _box(self, lo: Pos, hi: Pos) -> tuple[dict[Pos, str], dict[Pos, dict[str, str]]]:
        """Every non-air block in the box, listed in x-slabs of at most ``BOX_CELLS`` cells (a
        listing stops at 4096 blocks: a 6-15-block tree spot's box is 3-4 listings)."""
        ids: dict[Pos, str] = {}
        states: dict[Pos, dict[str, str]] = {}
        for slo, shi in box_tiles(lo, hi):
            r = await self.client.state_blocks(min=list(slo), max=list(shi), limit=4096)
            if r.get("truncated"):
                raise SetupFailed(f"block box {slo}..{shi} truncated")
            if r.get("unloaded_chunks"):
                raise SetupFailed(f"block box {slo}..{shi} has unloaded chunks")
            for b in r.get("blocks") or []:
                p = tuple(int(v) for v in b["pos"])
                ids[p] = str(b["id"])  # type: ignore[index]
                if b.get("state"):
                    states[p] = {str(k): str(v) for k, v in b["state"].items()}  # type: ignore[index]
        return ids, states

    async def _wait_loaded(self, center: Pos, *, radius: int = 24, timeout_s: float = 12.0) -> bool:
        """After the anchor teleport: wait until the chunks around it are loaded (block listings never load chunks)."""
        t0 = time.monotonic()
        while time.monotonic() - t0 < timeout_s:
            try:
                r = await self.client.state_blocks(center=list(center), radius=radius, ids=["minecraft:bedrock"], limit=1)
                if not r.get("unloaded_chunks"):
                    return True
            except Exception:  # noqa: BLE001
                pass
            await asyncio.sleep(0.5)
        self.sampling.append(f"chunks around {center} not all loaded after {timeout_s:.0f}s")
        return False

    async def _sample_tree(self, center: Pos) -> Spot | None:
        cx, cy, cz = center
        r = await self.client.state_blocks(center=[cx, cy, cz], radius=32, ids=list(LOG_IDS), limit=4096)
        logs = {q: b for q, b in blocks_from_listing(r.get("blocks") or []).items() if b in LOG_IDS}
        if self.task.woods:
            keep = {f"minecraft:{w}_log" for w in self.task.woods}
            logs = {q: b for q, b in logs.items() if b in keep}
        cands = sorted({(x, y, z) for (x, y, z) in logs if (x, y - 1, z) not in logs})
        self.rng.shuffle(cands)
        for base in cands[:12]:
            bx, by, bz = base
            rr = int(math.ceil(self.task.dmax)) + 3
            lo, hi = (bx - rr, by - 4, bz - rr), (bx + rr, by + 5, bz + rr)
            try:
                ids, _ = await self._box(lo, hi)
            except SetupFailed as exc:
                self.sampling.append(str(exc))
                continue
            if base not in trunk_bases(ids):
                self.sampling.append(f"{base}: not a natural trunk")
                continue
            spots = tree_spots(ids, base, dmin=self.task.dmin, dmax=self.task.dmax, need_sight=self.variant == "facing")
            if not spots:
                self.sampling.append(f"{base}: no safe spot {self.task.dmin}-{self.task.dmax} blocks away")
                continue
            pos, yaw, pitch = self.rng.choice(spots)
            if self.variant != "facing":
                yaw, pitch = round(self.rng.uniform(-180.0, 180.0), 1), 0.0
            d = math.hypot(pos[0] - bx, pos[2] - bz)
            blo = (min(pos[0], bx) - 6, min(pos[1], by) - 4, min(pos[2], bz) - 6)
            bhi = (max(pos[0], bx) + 6, max(pos[1], by) + 9, max(pos[2], bz) + 6)
            return Spot(pos, yaw, pitch, base, blo, bhi, note=f"{ids.get(base)} trunk at {d:.1f} blocks")
        return None

    async def _sample_flat(self, center: Pos) -> Spot | None:
        for _ in range(8):
            cx, cz = center[0] + self.rng.randint(-20, 20), center[2] + self.rng.randint(-20, 20)
            lo, hi = (cx - 5, center[1] - 12, cz - 5), (cx + 5, center[1] + 12, cz + 5)
            try:
                ids, _ = await self._box(lo, hi)
            except SetupFailed as exc:
                self.sampling.append(str(exc))
                continue
            spots = flat_spots(ids, (cx, center[1], cz), radius=1, y_band=10)
            if spots:
                pos = self.rng.choice(spots)
                return Spot(pos, round(self.rng.uniform(-180.0, 180.0), 1), 0.0, None, (pos[0] - 8, pos[1] - 8, pos[2] - 8), (pos[0] + 8, pos[1] + 6, pos[2] + 8), note="flat")
            self.sampling.append(f"({cx},{cz}): no safe flat spot")
        return None

    async def _sample_walk(self, center: Pos) -> Spot | None:
        for _ in range(10):
            cx, cz = center[0] + self.rng.randint(-12, 12), center[2] + self.rng.randint(-12, 12)
            try:
                ids, _ = await self._box((cx - 3, center[1] - 12, cz - 3), (cx + 3, center[1] + 12, cz + 3))
            except SetupFailed as exc:
                self.sampling.append(str(exc))
                continue
            starts = flat_spots(ids, (cx, center[1], cz), radius=1, y_band=10)
            if not starts:
                self.sampling.append(f"({cx},{cz}): no safe start")
                continue
            start = self.rng.choice(starts)
            for _ in range(6):
                ang = self.rng.uniform(-math.pi, math.pi)
                dist = self.rng.uniform(self.task.dmin, self.task.dmax)
                tx, tz = int(round(start[0] + math.cos(ang) * dist)), int(round(start[2] + math.sin(ang) * dist))
                lo = (min(start[0], tx) - 2, start[1] - 8, min(start[2], tz) - 2)
                hi = (max(start[0], tx) + 2, start[1] + 8, max(start[2], tz) + 2)
                try:
                    line_ids, _ = await self._box(lo, hi)
                except SetupFailed as exc:
                    self.sampling.append(str(exc))
                    continue
                w = walk_line(line_ids, start, (tx, tz))
                if w is None:
                    self.sampling.append(f"{start} -> ({tx},{tz}): line not walkable")
                    continue
                note = f"walk {w['distance']} b: {w['step_ups']} up, {w['step_downs']} down, {w['plants']} plants on the line"
                return Spot(start, round(self.rng.uniform(-180.0, 180.0), 1), 0.0, w["target"], (start[0] - 4, start[1] - 4, start[2] - 4), (start[0] + 4, start[1] + 4, start[2] + 4), note=note)
        return None

    async def setup(self, setup: ScenarioSetup) -> dict[str, Any]:
        order = [setup.variant] + [v for v in self.anchors if v != setup.variant]
        last: dict[str, Any] | None = None
        for v in order[:3]:
            last = await super().setup(setup.model_copy(update={"variant": v}))
            anchor = (((last.get("record") or {}).get("anchors") or {}).get("player_start") or {}).get("pos")
            if not anchor:
                p = await self.client.state_player(inventory=False)
                anchor = p.get("pos")
            center = (int(math.floor(anchor[0])), int(math.floor(anchor[1])), int(math.floor(anchor[2])))
            await self._wait_loaded(center)
            sampler = {"tree": self._sample_tree, "walk": self._sample_walk}.get(self.task.sampler, self._sample_flat)
            spot = await sampler(center)
            if spot is not None:
                self.spot = spot
                await self._place(spot)
                last["bench"] = {"anchor_variant": v, "anchor": list(center), "spot": self.spot.as_dict(), "kit": [list(k) for k in self.task.kit], "sampling": self.sampling[-12:]}
                return last
            self.sampling.append(f"variant {v}: no spot")
            await self.stop_scenario("bench: no spot near this anchor")
        raise SetupFailed(f"no {self.task.sampler} spot near anchors {order[:3]}: {'; '.join(self.sampling[-6:])}")

    async def _place(self, spot: Spot) -> None:
        x, y, z = spot.pos
        cmds = [spot.tp(), "/clear @p", "/effect clear @p", "/time set 1000", "/weather clear"]
        cmds += [f"/kill @e[type=minecraft:{m},x={x},y={y},z={z},distance=..48]" for m in HOSTILES]
        cmds.append(f"/kill @e[type=minecraft:item,x={x},y={y},z={z},distance=..48]")
        cmds += [f"/give @p {item} {n}" for item, n in self.task.kit]
        cmds.append(spot.tp())
        for c in cmds:
            await self.command(c)
        if spot.box_min and spot.box_max:
            lo, hi = spot.box_min, spot.box_max
            for _ in range(3):  # a box over the 4096-block listing limit shrinks (restore what fits)
                try:
                    self.snapshot = await self._box(lo, hi)
                    break
                except SetupFailed as exc:
                    self.sampling.append(f"snapshot: {exc}")
                    lo, hi = (lo[0] + 2, lo[1] + 1, lo[2] + 2), (hi[0] - 2, hi[1] - 2, hi[2] - 2)
            self.spot = spot = Spot(spot.pos, spot.yaw, spot.pitch, spot.target, lo, hi, spot.note)

    async def restore_world(self) -> dict[str, Any]:
        spot = self.spot
        if spot is None or self.snapshot is None or spot.box_min is None or spot.box_max is None:
            return {"restored": 0, "skipped": "no snapshot"}
        after = await self._box(spot.box_min, spot.box_max)
        cmds = restore_commands(self.snapshot[0], self.snapshot[1], after[0], after[1])
        failed = 0
        for c in cmds[:2000]:
            try:
                await self.client.world_command(c)
            except Exception:  # noqa: BLE001
                failed += 1
        x, y, z = spot.pos
        try:
            await self.client.world_command(f"/kill @e[type=minecraft:item,x={x},y={y},z={z},distance=..64]")
        except Exception:  # noqa: BLE001
            pass
        return {"restored": len(cmds) - failed, "failed": failed, "changed": len(cmds)}

    async def stop_scenario(self, reason: str) -> dict[str, Any] | None:
        if self.spot is not None and self.restore is None:
            try:
                self.restore = await self.restore_world()
            except Exception as exc:  # noqa: BLE001
                self.restore = {"error": f"{type(exc).__name__}: {exc}"}
        return await super().stop_scenario(reason)


class BenchDirector(SegmentDirector):
    """A segment attempt that also feeds the trial scorer (oracle samples once the trial started)."""

    scorer: TrialScorer
    task: BenchTask | None = None
    motor_report: dict[str, Any] | None = None

    def after_setup(self, spec: SegmentSpec, setup: Mapping[str, Any]) -> SegmentSpec:
        spot = getattr(self.arena, "spot", None)
        task = self.task or getattr(self.arena, "task", None)
        if task is None or spot is None:
            return spec
        return task.retarget(spec, spot)

    async def _finish(self, clock: Any, t_wall0: float) -> Any:  # type: ignore[override]
        body = getattr(getattr(self, "agent", None), "body", None)
        rep = getattr(body, "motor_report", None)
        if callable(rep):
            try:
                self.motor_report = rep()
            except Exception:  # noqa: BLE001 - reporting only
                self.motor_report = None
        return await super()._finish(clock, t_wall0)

    def _note_sample(self, s: OracleSample) -> None:
        super()._note_sample(s)
        sc = getattr(self, "scorer", None)
        if sc is None:
            return
        if self.w.igt0 is not None and not sc.active:
            sc.active = True
        sc.on_sample(s)


# --- one batch --------------------------------------------------------------------------------------------------------


def _model_calls(attempt: Mapping[str, Any]) -> dict[str, int]:
    roles = ((attempt.get("model_calls") or {}).get("by_role") or {}) if isinstance(attempt.get("model_calls"), Mapping) else {}
    return {r: int(v.get("calls", 0)) for r, v in roles.items()}


def _stuck_events(evidence_dir: Path, attempt: Mapping[str, Any]) -> int:
    n = 1 if attempt.get("outcome") == "stuck" else 0
    try:
        with (evidence_dir / "decisions.jsonl").open() as fh:
            for line in fh:
                if '"stall_detected"' in line or '"loop_detected"' in line:
                    n += 1
    except OSError:
        pass
    n += sum(int(c) for k, c in (attempt.get("skill_results") or {}).items() if "stuck" in k)
    return n


GAIT_SUM_KEYS = ("sneak_toggles", "jumps", "step_jumps", "stops", "glances", "probe_tracks", "stalls", "ticks", "sneak_ticks", "blocks")


def gait_from_events(evidence_dir: Path) -> dict[str, Any] | None:
    """Per-trial gait: every ``gait_report`` event (one per ``walk_to``) summed, plus rates (per 10
    blocks walked, blocks per IGT second while walking). None when the trial walked nowhere."""
    walks: list[dict[str, Any]] = []
    try:
        with (evidence_dir / "events.jsonl").open() as fh:
            for line in fh:
                if '"gait_report"' not in line:
                    continue
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                if rec.get("kind") == "gait_report":
                    walks.append(rec)
    except OSError:
        return None
    if not walks:
        return None
    tot: dict[str, float] = {k: 0.0 for k in GAIT_SUM_KEYS}
    for w in walks:
        m = w.get("metrics") or {}
        for k in GAIT_SUM_KEYS:
            v = m.get(k)
            if isinstance(v, (int, float)):
                tot[k] += float(v)
    blocks, ticks = tot["blocks"], tot["ticks"]
    per10 = (lambda n: round(10.0 * n / blocks, 2)) if blocks > 0.5 else (lambda n: None)
    return {
        "walks": len(walks),
        "walks_ok": sum(1 for w in walks if w.get("ok")),
        "reasons": sorted({str(w.get("reason")) for w in walks if not w.get("ok")}),
        **{k: (round(v, 2) if k == "blocks" else int(v)) for k, v in tot.items()},
        "bps_igt": round(blocks / (ticks / 20.0), 2) if ticks > 0 else None,
        "sneak_toggles_per_10": per10(tot["sneak_toggles"]),
        "jumps_per_10": per10(tot["jumps"]),
        "stops_per_10": per10(tot["stops"]),
    }


def trial_row(task: BenchTask, executor: str, variant: str, version: str, index: int, attempt: Mapping[str, Any], arena: BenchArena, scorer: TrialScorer, settings: Any) -> dict[str, Any]:
    ev = Path(str(attempt.get("evidence_dir") or "."))
    calls = _model_calls(attempt)
    vis = getattr(settings, "vision", None)
    return {
        "t": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "task": task.id,
        "task_name": task.name,
        "version": version,
        "fix": attempt.get("fix_applied") or "",
        "executor": executor,
        "variant": variant,
        "vision": bool(vis is not None and vis.enabled),
        "trial": index,
        "attempt_id": attempt.get("attempt_id"),
        "success": attempt.get("outcome") == "passed",
        "outcome": attempt.get("outcome"),
        "cause": str(attempt.get("failure_cause") or "")[:300],
        "igt_s": attempt.get("igt_s"),
        "wall_s": attempt.get("rta_s"),
        "igt_budget_s": task.igt_budget_s,
        **({"dist": [task.dmin, task.dmax], "woods": list(task.woods) if task.woods else None} if task.sampler == "tree" else {}),
        **scorer.result(),
        "deaths": max(scorer.deaths, int(attempt.get("deaths") or 0)),
        "stuck_events": _stuck_events(ev, attempt),
        "model_calls": sum(calls.values()),
        "model_calls_by_role": calls,
        "pauses": (attempt.get("pauses") or {}).get("count"),
        "paused_s": (attempt.get("pauses") or {}).get("paused_s"),
        "skills": attempt.get("skill_results"),
        "gait": gait_from_events(ev),
        "spot": arena.spot.as_dict() if arena.spot else None,
        "anchor_variant": (attempt.get("scenario") or {}).get("variant"),
        "restore": arena.restore,
        "evidence_dir": str(ev),
    }


def _append_jsonl(path: Path, row: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, default=str) + "\n")


BATCH_STOP_OUTCOMES = frozenset({"refused", "game_unavailable", "aborted"})
"""Outcomes that end a batch: the next attempt could not start safely, or the batch was
interrupted (SIGTERM / SIGHUP reach the running attempt as a cancellation and end it ``aborted``;
2026-10-06 23:08 a SIGTERM aborted one trial and the batch went on with the next)."""


def build_rocket_policy() -> Any:
    from rsg.policy_rocket.policy import RocketPolicy

    return RocketPolicy()


async def run_batch(
    task: BenchTask,
    *,
    n: int,
    executor: str,
    variant: str,
    settings: Any,
    out: Path,
    version: str = "",
    fix_note: str = "",
    anchors: Sequence[int] = (0, 1, 2, 3, 4, 5, 6, 7),
    seed: int | None = None,
    operator_log: Path | None = None,
    arena_factory: Any = None,
    options_kw: Mapping[str, Any] | None = None,
    director_kw: Mapping[str, Any] | None = None,
    dist: tuple[float, float] | None = None,
    woods: Sequence[str] | None = None,
    background: bool = False,
    mode: str = "validation",
    think_pause: str | None = None,
    background_factory: Any = None,
    arbiter: str = "llm",
    tier: str = "pause",
    wall_budget_s: float | None = None,
) -> list[dict[str, Any]]:
    """``n`` trials of ``task``; returns (and appends to ``results.jsonl``) one row per trial and
    rewrites ``dashboard.md``. Stops early when the game is unavailable or an attempt is refused.

    ``background``: input through the practice mod (:class:`rsg.live.background.BackgroundInput`;
    frames from the mod's framebuffer with frame_export on, else the window image), never activating the game window, so the operator can
    keep using the Mac. ``mode``: ``validation`` (VALIDATION / VALIDATOR) or ``training``
    (TRAINING / TRAINER: the arena's oracle client also holds SYNC_STEPPING, so operator pauses
    and, by default, think pauses freeze ticks instead of opening the pause menu).
    ``think_pause``: ``tick_freeze`` | ``menu`` (default: ``tick_freeze`` in training, else ``menu``).
    ``arbiter``: ``llm`` (default: the Claude skill picker decides, the coded scheduler is its fallback)
    or ``coded`` (the comparison arm). Recorded in every row (``arbiter``).
    ``tier``: ``pause`` (default: the world is frozen while Claude thinks) or ``realtime`` (no think
    pauses: the picker and the spotter answer while the world runs, so their latency is in the
    IGT; the realtime numbers). Recorded in every row (``tier``)."""
    from rsg.core.ruleset import ProcessRole, Ruleset, RunMode, TimingTier, active_ruleset, install_ruleset

    if dist is not None:
        task = dataclasses.replace(task, dmin=float(dist[0]), dmax=float(dist[1]))
    if woods:
        task = dataclasses.replace(task, woods=tuple(woods))
    if variant not in task.variants:
        raise ValueError(f"task {task.id} has variants {task.variants}, not {variant!r}")
    if executor not in ("scripted", "rocket"):
        raise ValueError(f"unknown executor {executor!r}")
    if arbiter not in ("llm", "coded"):
        raise ValueError(f"arbiter must be llm or coded, not {arbiter!r}")
    if tier not in ("pause", "realtime"):
        raise ValueError(f"tier must be pause or realtime, not {tier!r}")
    if tier == "realtime":
        settings = realtime_settings(settings)
    if mode not in BENCH_MODES:
        raise ValueError(f"bench mode must be one of {sorted(BENCH_MODES)}, not {mode!r}")
    think_pause = think_pause or ("tick_freeze" if mode == "training" else "menu")
    if think_pause not in ("tick_freeze", "menu"):
        raise ValueError(f"think_pause must be tick_freeze or menu, not {think_pause!r}")
    ruleset = active_ruleset()
    if ruleset is None:
        rm, role = BENCH_MODES[mode]
        ruleset = install_ruleset(Ruleset.for_mode(rm, role, tier=TimingTier.REALTIME if tier == "realtime" else TimingTier.PAUSE, run_id=f"bench-{task.id}"))
    elif ruleset.mode.value != mode:
        raise ValueError(f"bench mode {mode!r} but this process already runs {ruleset.mode.value} / {ruleset.role.value}")
    rng = random.Random(seed if seed is not None else time.time_ns())
    policy = build_rocket_policy() if executor == "rocket" else None
    rows: list[dict[str, Any]] = []
    crashes = 0
    for i in range(n):
        v = rng.choice(list(anchors))
        spec = task.spec(executor, v)
        if wall_budget_s is not None:
            spec = spec.model_copy(update={"wall_budget_s": float(wall_budget_s)})
        scorer = TrialScorer()
        kw = dict(task=task, variant=variant, rng=rng, anchors=anchors, scorer=scorer)
        arena = arena_factory(ruleset, **kw) if arena_factory is not None else BenchArena.for_task(ruleset, **kw)
        attempt_id = f"{time.strftime('%Y%m%d-%H%M%S')}-{task.id}-{executor}-{variant}-{i + 1:02d}"
        opts = DirectorOptions(
            out_root=out / "trials",
            arbiter=arbiter,
            knowledge_mode="none",
            operator_log=operator_log,
            sample_period_s=0.25,
            fix_note=fix_note,
            attempt_id=attempt_id,
            skill_policy=policy,
            input_path="mod" if background else "os",
            think_pause=think_pause,
            **{"frame_period_s": 15.0, "verify_fov": arena_factory is None, "check_screen_lock": arena_factory is None, **dict(options_kw or {})},
        )
        dkw = dict(director_kw or {})
        if background:
            # a fresh mod-input session per trial (the body's stop disengages and closes it)
            if background_factory is not None:
                bg = background_factory(ruleset)
            else:
                from .background import BackgroundInput

                bg = BackgroundInput(ruleset)
            dkw.setdefault("body_factory", bg.body_factory)
            dkw.setdefault("activate", bg.activate)
        director = BenchDirector(spec, settings, ruleset, arena=arena, options=opts, **dkw)
        director.scorer = scorer
        director.task = task
        import logging

        import rsg.motor.primitives  # noqa: F401 - its import sets the trace logger's default level first

        logging.getLogger("rsg.motor.trace").setLevel(logging.INFO)  # run.log: one line per primitive (where the IGT went)
        attempt = await director.run()
        row = trial_row(task, executor, variant, version, i + 1, attempt, arena, scorer, settings)
        row["input_path"] = attempt.get("input_path") or ("mod" if background else "os")
        row["capture_path"] = attempt.get("capture_path")
        row["mode"] = attempt.get("mode") or f"{ruleset.mode.value}/{ruleset.role.value}"
        row["think_pause"] = (attempt.get("think_pause") or {}).get("mode", think_pause)
        row["arbiter"] = arbiter
        row["tier"] = tier
        if tier == "realtime":
            row["think_pause"] = "none"
        row["motor_fast_path"] = director.motor_report
        g = row.get("gait") or {}
        if g:
            # jumps the oracle cannot match to a step up (an upper bound on blind jumps)
            row["gait"]["jumps_not_steps"] = max(0, int(g.get("jumps") or 0) - int(row.get("oracle_step_ups") or 0))
        if arena.sampling:
            row["sampling"] = arena.sampling[-8:]
        try:
            director.ev.write_json("bench.json", row)
        except Exception:  # noqa: BLE001
            pass
        _append_jsonl(out / "results.jsonl", row)
        rows.append(row)
        write_dashboard(out)
        if row["outcome"] in BATCH_STOP_OUTCOMES:
            break
        crashes = crashes + 1 if row["outcome"] == "crashed" else 0
        if crashes >= 2:
            break
    return rows


# --- report -----------------------------------------------------------------------------------------------------------


def load_rows(path: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    if not path.exists():
        return rows
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return rows


def _pct(xs: Sequence[float], q: float) -> float | None:
    if not xs:
        return None
    s = sorted(xs)
    k = (len(s) - 1) * q
    lo, hi = math.floor(k), math.ceil(k)
    return s[lo] if lo == hi else s[lo] + (s[hi] - s[lo]) * (k - lo)


def summarize(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    scored = [r for r in rows if r.get("outcome") not in ("refused",)]
    ok = [r for r in scored if r.get("success")]
    igt_ok = [float(r["igt_s"]) for r in ok if r.get("igt_s") is not None]
    causes: dict[str, int] = {}
    for r in scored:
        if not r.get("success"):
            c = f"{r.get('outcome')}: {str(r.get('cause') or '')[:60]}"
            causes[c] = causes.get(c, 0) + 1
    return {
        "n": len(scored),
        "refused": len(rows) - len(scored),
        "success": len(ok),
        "rate": (len(ok) / len(scored)) if scored else None,
        "igt_median": statistics.median(igt_ok) if igt_ok else None,
        "igt_p90": _pct(igt_ok, 0.9),
        "wall_median": statistics.median([float(r["wall_s"]) for r in scored if r.get("wall_s") is not None]) if scored else None,
        "falls": sum(int(r.get("falls") or 0) for r in scored),
        "trials_with_falls": sum(1 for r in scored if r.get("falls")),
        "water": sum(int(r.get("water_contacts") or 0) for r in scored),
        "lava": sum(int(r.get("lava_contacts") or 0) for r in scored),
        "damage": round(sum(float(r.get("damage_total") or 0.0) for r in scored), 1),
        "deaths": sum(int(r.get("deaths") or 0) for r in scored),
        "stuck": sum(int(r.get("stuck_events") or 0) for r in scored),
        "model_calls": (sum(int(r.get("model_calls") or 0) for r in scored) / len(scored)) if scored else None,
        "causes": dict(sorted(causes.items(), key=lambda kv: -kv[1])[:3]),
    }


def summarize_gait(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any] | None:
    """Gait over the trials that walked (their ``gait`` sums): blocks per IGT second while walking,
    sneak toggles / jumps / stops per 10 blocks, jumps the oracle saw no step for, and the motor
    fast path's perception latency (median of the trials' p50)."""
    gs = [(r, r["gait"]) for r in rows if isinstance(r.get("gait"), Mapping) and (r["gait"].get("blocks") or 0) > 0]
    if not gs:
        return None
    blocks = sum(float(g.get("blocks") or 0.0) for _, g in gs)
    ticks = sum(float(g.get("ticks") or 0.0) for _, g in gs)
    tot = lambda k: sum(int(g.get(k) or 0) for _, g in gs)  # noqa: E731
    per10 = lambda n: round(10.0 * n / blocks, 2) if blocks > 0.5 else None  # noqa: E731
    bps = [float(g["bps_igt"]) for _, g in gs if g.get("bps_igt") is not None]
    fast = [float(((r.get("motor_fast_path") or {}).get("fast_ms") or {}).get("p50")) for r, _ in gs if ((r.get("motor_fast_path") or {}).get("fast_ms") or {}).get("p50") is not None]
    return {
        "trials": len(gs),
        "walks": tot("walks"),
        "blocks": round(blocks, 1),
        "bps_igt": round(blocks / (ticks / 20.0), 2) if ticks > 0 else None,
        "bps_igt_median": round(statistics.median(bps), 2) if bps else None,
        "sneak_toggles_per_10": per10(tot("sneak_toggles")),
        "jumps_per_10": per10(tot("jumps")),
        "step_jumps": tot("step_jumps"),
        "jumps": tot("jumps"),
        "jumps_not_steps": sum(int(g.get("jumps_not_steps") or 0) for _, g in gs),
        "stops_per_10": per10(tot("stops")),
        "fast_ms_p50": round(statistics.median(fast), 1) if fast else None,
    }


def realtime_settings(settings: Any) -> Any:
    """The settings for a realtime-tier batch: the Claude picker and spotter may answer while the
    world runs (``allow_realtime``); their latency then counts as in-game time."""
    m = settings.models
    upd: dict[str, Any] = {"models": m.model_copy(update={"llm_arbiter": m.llm_arbiter.model_copy(update={"allow_realtime": True})})}
    if getattr(settings, "vision", None) is not None:
        upd["vision"] = settings.vision.model_copy(update={"allow_realtime": True})
    return settings.model_copy(update=upd)


def input_mode_label(row: Mapping[str, Any]) -> str:
    """``os / validation`` (rows before the column existed were OS input under VALIDATION),
    ``mod (frames mod) / training (tick)`` ...: the dashboard's input-path, capture-path and run-mode
    column (the capture path is shown when the row records one: ``mod`` = the practice mod's own
    framebuffer, ``window`` = the window image)."""
    inp = str(row.get("input_path") or "os")
    cap = row.get("capture_path")
    if cap:
        inp += f" (frames {cap})"
    mode = str(row.get("mode") or "validation/validator").split("/", 1)[0]
    if row.get("tier") == "realtime":
        return f"{inp} / {mode} realtime (no think pauses)"
    tp = row.get("think_pause")
    return f"{inp} / {mode}" + (" (tick)" if tp == "tick_freeze" else "")


def executor_label(row: Mapping[str, Any]) -> str:
    """``scripted + claude picker`` / ``scripted + coded``: the executor and who picked the skills
    (rows before the ``arbiter`` field existed ran the coded scheduler)."""
    arb = str(row.get("arbiter") or "coded")
    return f"{row.get('executor')} + {'claude picker' if arb == 'llm' else arb}"


def _f(v: Any, fmt: str = "{:.0f}") -> str:
    return "-" if v is None else fmt.format(v)


def render_dashboard(rows: Sequence[Mapping[str, Any]], task_notes: Mapping[str, str] | None = None) -> str:
    out = [
        "# Micro-bench dashboard",
        "",
        f"Updated {time.strftime('%Y-%m-%d %H:%M:%S')}. Every trial is set up and scored by the practice oracle only "
        "(success = the exit gate; IGT from oracle ticks; falls = drops > 2 blocks; water = entries into water). "
        "IGT median / p90 are over successful trials. Rows: `results.jsonl`; evidence: `trials/`.",
        "",
    ]
    by_task: dict[str, list[Mapping[str, Any]]] = {}
    for r in rows:
        by_task.setdefault(str(r.get("task")), []).append(r)
    for tid in sorted(by_task):
        t = TASKS.get(tid)
        out += [f"## {tid} {t.name if t else ''}: {t.title if t else ''}".rstrip(), ""]
        out += [
            "| version / fix | executor | variant | vision | input (frames) / mode | n | success | median IGT s | p90 IGT s | median wall s | falls (trials) | water | damage | deaths | stuck | model calls / trial | notes |",
            "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|",
        ]
        groups: dict[tuple[str, str, str, bool, str], list[Mapping[str, Any]]] = {}
        order: list[tuple[str, str, str, bool, str]] = []
        for r in by_task[tid]:
            label = str(r.get("version") or r.get("fix") or "-")
            if r.get("dist"):
                label += f" (trees {r['dist'][0]:g}-{r['dist'][1]:g} b{', ' + '/'.join(r['woods']) if r.get('woods') else ''})"
            k = (label, executor_label(r), str(r.get("variant")), bool(r.get("vision")), input_mode_label(r))
            if k not in groups:
                order.append(k)
            groups.setdefault(k, []).append(r)
        for k in order:
            s = summarize(groups[k])
            notes = "; ".join(f"{c} x{n}" for c, n in s["causes"].items()).replace("|", "/")
            if s["refused"]:
                notes = f"{s['refused']} refused; {notes}"
            rate = "-" if s["rate"] is None else f"{s['success']}/{s['n']} ({100 * s['rate']:.0f}%)"
            out.append(
                f"| {k[0]} | {k[1]} | {k[2]} | {'on' if k[3] else 'off'} | {k[4]} | {s['n']} | {rate} | {_f(s['igt_median'], '{:.1f}')} | {_f(s['igt_p90'], '{:.1f}')} | "
                f"{_f(s['wall_median'])} | {s['falls']} ({s['trials_with_falls']}) | {s['water']} | {s['damage']} | {s['deaths']} | {s['stuck']} | {_f(s['model_calls'], '{:.1f}')} | {notes} |"
            )
        out.append("")
        gait_rows = [(k, summarize_gait(groups[k])) for k in order]
        gait_rows = [(k, g) for k, g in gait_rows if g is not None]
        if gait_rows:
            out += [
                "Gait (every walk_to of the trials: the motor's gait trace; steps from oracle samples):",
                "",
                "| version / fix | input (frames) / mode | trials | walks | blocks | b/s IGT (all) | b/s IGT (median trial) | sneak toggles / 10 b | jumps / 10 b | jumps onto confirmed steps | jumps without an oracle step | stops / 10 b | fast path p50 ms |",
                "|---|---|---|---|---|---|---|---|---|---|---|---|---|",
            ]
            for k, g in gait_rows:
                out.append(
                    f"| {k[0]} | {k[4]} | {g['trials']} | {g['walks']} | {g['blocks']} | {_f(g['bps_igt'], '{:.2f}')} | {_f(g['bps_igt_median'], '{:.2f}')} | {_f(g['sneak_toggles_per_10'], '{:.2f}')} | "
                    f"{_f(g['jumps_per_10'], '{:.2f}')} | {g['step_jumps']}/{g['jumps']} | {g['jumps_not_steps']} | {_f(g['stops_per_10'], '{:.2f}')} | {_f(g['fast_ms_p50'], '{:.1f}')} |"
                )
            out.append("")
        if task_notes and task_notes.get(tid):
            out += [task_notes[tid].rstrip(), ""]
    if not by_task:
        out.append("No trials yet.")
    return "\n".join(out) + "\n"


def write_dashboard(out: Path) -> Path:
    path = out / "dashboard.md"
    notes = {}
    nd = out / "notes"
    if nd.is_dir():
        notes = {f.stem: f.read_text(encoding="utf-8") for f in nd.glob("*.md")}  # notes/<task id>.md: findings shown under the task's table
    path.write_text(render_dashboard(load_rows(out / "results.jsonl"), notes), encoding="utf-8")
    return path


# --- entry ------------------------------------------------------------------------------------------------------------


def default_out(settings: Any) -> Path:
    """``<paths.live_dir>/bench`` (the persistent live workspace; never /tmp, rsg.live.paths)."""
    from .paths import live_paths

    return live_paths(settings).bench


def parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="python -m rsg.live.bench", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("task")
    r.add_argument("--n", type=int, default=10)
    r.add_argument("--executor", default="scripted", choices=["scripted", "rocket"])
    r.add_argument("--variant", default=None, help="the task's variant (T1: random | facing); default: its first")
    r.add_argument("--version", default="", help="label of the code version / fix under test (dashboard rows group by it)")
    r.add_argument("--fix-note", default="")
    r.add_argument("--anchors", default="0,1,2,3,4,5,6,7", help="spawn.structureless variants used as anchors")
    r.add_argument("--seed", type=int, default=None)
    r.add_argument("--vision", default=None, choices=["on", "off"])
    r.add_argument("--dist", default=None, help="tree tasks: target trunk distance band DMIN-DMAX blocks (e.g. 6-15); default: the task's")
    r.add_argument("--woods", default=None, help="tree tasks: only these woods, comma-separated (e.g. oak,birch,dark_oak)")
    r.add_argument("--out", default=None)
    r.add_argument("--operator-log", default=None)
    r.add_argument("--config", default=None)
    r.add_argument("--background", action="store_true", help="input through the practice mod (remote_input); frames from the mod's own framebuffer when frame_export is enabled in the practice config (capture_path mod), else the window image (stale while fully covered); never activates the game window, so the Mac stays usable")
    r.add_argument("--mode", default="validation", choices=sorted(BENCH_MODES), help="validation (default) | training: TRAINING / TRAINER, oracle tick freeze for think and operator pauses")
    r.add_argument("--think-pause", default=None, choices=["tick_freeze", "menu"], help="default: tick_freeze in training, menu otherwise")
    r.add_argument("--arbiter", default="llm", choices=["llm", "coded"], help="llm (default): the Claude skill picker; coded: the comparison arm")
    r.add_argument("--wall-budget", type=float, default=None, help="wall seconds per trial (default: the task's, max(180, 5 x IGT budget + 60))")
    r.add_argument("--tier", default="pause", choices=["pause", "realtime"], help="pause (default): the world is frozen while Claude thinks; realtime: no think pauses (model latency counts as IGT)")
    rp = sub.add_parser("report")
    rp.add_argument("--out", default=None)
    rp.add_argument("--config", default=None)
    sub.add_parser("list")
    return ap


def main(argv: list[str] | None = None) -> int:
    import signal

    a = parser().parse_args(argv)
    if a.cmd == "list":
        for t in TASKS.values():
            print(f"{t.id:3s} {t.name:22s} {t.sampler:5s} igt<={t.igt_budget_s:.0f}s variants={','.join(t.variants)} rocket={'yes' if t.rocket else 'no'}  {t.title}")
        return 0
    from .profile import live_settings

    settings = live_settings(a.config)
    out = Path(a.out) if a.out else default_out(settings)
    if a.cmd == "report":
        p = write_dashboard(out)
        print(p.read_text())
        return 0
    from .__main__ import apply_model_flags

    task = get_task(a.task)
    settings = apply_model_flags(settings, argparse.Namespace(vision=a.vision))

    def _term(signum: int, frame: Any) -> None:  # noqa: ARG001
        raise SystemExit(143)

    signal.signal(signal.SIGTERM, _term)
    signal.signal(signal.SIGHUP, _term)
    rows = asyncio.run(
        run_batch(
            task,
            n=a.n,
            executor=a.executor,
            variant=a.variant or task.variants[0],
            settings=settings,
            out=out,
            version=a.version,
            fix_note=a.fix_note,
            anchors=[int(x) for x in str(a.anchors).split(",") if x.strip()],
            seed=a.seed,
            operator_log=Path(a.operator_log) if a.operator_log else None,
            dist=tuple(float(x) for x in str(a.dist).split("-", 1)) if a.dist else None,  # type: ignore[arg-type]
            woods=[w.strip() for w in str(a.woods).split(",") if w.strip()] if a.woods else None,
            background=a.background,
            mode=a.mode,
            think_pause=a.think_pause,
            arbiter=a.arbiter,
            tier=a.tier,
            wall_budget_s=a.wall_budget,
        )
    )
    keys = ("trial", "outcome", "input_path", "capture_path", "mode", "think_pause", "igt_s", "wall_s", "falls", "water_contacts", "damage_total", "stuck_events", "model_calls", "cause", "evidence_dir")
    print(json.dumps({"task": task.id, "trials": [{k: r.get(k) for k in keys} for r in rows], "summary": summarize(rows)}, indent=1, default=str))
    return 0 if rows and all(r["outcome"] not in ("refused", "game_unavailable", "crashed") for r in rows) else 1


if __name__ == "__main__":
    sys.exit(main())

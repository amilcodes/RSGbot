"""SpatialMemory: a coarse, perception-only map of where the agent has been (and what it saw there).

A long run gets stuck when it forgets the ground it already covered: it walks the same 20 blocks
back and forth, re-explores a sector it already searched, or plans into the cell where it was
blocked twice. This module keeps an approximate record, built ONLY from what the agent perceives:

* F3 position / dimension / facing / biome / targeted block (through the WorldView),
* HUD flags (underwater, in lava), death, perception hazards and detector classes,
* vision-spotter targets (absolute look yaw + the model's distance estimate: marked approximate),
* skill outcomes (``motor.blocked`` / ``fell`` / ``water_ahead`` / ``lava_ahead`` ...) and
  Commander failures linked by cell,
* CoordinateBook landmarks (portals, bed, chests ...) whose provenance is perception-derived.

Readings with a privileged provenance (the practice oracle, ``state_los``) are dropped at the
door: the oracle may be compared against a saved map offline, never fed into it.

Contents, per dimension:

* a grid of ``cell_blocks`` x ``cell_blocks`` cells (default 4): visits (entries), samples, IGT
  seconds spent, first / last IGT, y range, flags (water, lava, drop, cave, blocked, fell, died,
  mob), resources seen (kind -> count, last seen, exact or approximate position), biome, linked
  failure labels;
* a breadcrumb trail of F3 positions (a sample every ``sample_blocks`` moved or ``sample_s`` while
  moving; standing still extends the last sample), broken at deaths, transits and teleports;
* landmarks (own portal transits and deaths, plus mirrored CoordinateBook entries).

Derived views: explored extent per bearing sector (8 or 16 sectors, F3 yaw), frontier bearings
from here (least explored, not blocked), dead ends, revisit ratio, LOOP / STUCK detection, nearest
known resource per kind (distance + bearing), route back to a landmark along the trail, the
Nether <-> Overworld /8 mapping, and chunk / region / sector coverage for a coded search policy.
``map_text`` renders the Commander packet's MAP section: compact (<= ~120 tokens) by default, plus
the detail lines and a 15x15 ASCII top-down map on demand; ``save`` writes ``spatial.json`` and a
small top-down ``spatial.png``. ``python -m rsg.worldmodel.spatial <spatial.json>`` renders a saved
map; ``python -m rsg.worldmodel.spatial_replay <attempt dirs>`` replays saved attempts offline.

Conventions: F3 yaw 0 = south (+Z), 90 = west (-X), 180 = north (-Z), -90 = east (+X). The ASCII
and PNG maps put north (-Z) up and east (+X) right.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from pydantic import BaseModel, ConfigDict, Field

SCHEMA_VERSION = 1
SECTORS = 16
SECTOR_NAMES = ("S", "SSW", "SW", "WSW", "W", "WNW", "NW", "NNW", "N", "NNE", "NE", "ENE", "E", "ESE", "SE", "SSE")
TICKS_PER_SECOND = 20.0

FORBIDDEN_PROVENANCES = frozenset({"privileged", "state_los"})
"""Never fed into the map (practice oracle / Mineflayer state)."""

HOSTILE = frozenset(
    {"zombie", "skeleton", "creeper", "spider", "cave_spider", "witch", "drowned", "husk", "stray", "hoglin", "blaze", "ghast", "magma_cube", "wither_skeleton", "pillager", "phantom", "zoglin", "slime", "silverfish", "vindicator", "piglin_brute"}
)
RESOURCE_PRIORITY = (
    "ore:iron", "lava", "tree", "stone", "gravel", "ore:gold", "ore:coal", "structure:village", "structure", "mob:enderman", "mob:piglin",
    "warped_forest", "biome", "sand", "cave", "water", "ore", "obsidian", "chest",
)
LANDMARK_KINDS = (
    "ow_portal", "nether_portal", "bed_spawn", "bank_chest", "spare_kit_chest", "world_spawn", "death_point", "village", "ruined_portal",
    "shipwreck", "bastion", "fortress", "lava_pool", "warped_forest", "stronghold_estimate", "stronghold_entrance", "portal_room", "portal",
)
ROUTE_KINDS = ("ow_portal", "nether_portal", "portal", "bed_spawn", "bank_chest", "spare_kit_chest")
SECTOR8 = ("S", "SW", "W", "NW", "N", "NE", "E", "SE")  # 8 sectors, index 0 = yaw 0, increasing with F3 yaw

# the compact MAP's "near" line: which resource / landmark families matter in each phase (rsg/core/data/phases.yaml ids)
PHASE_RELEVANT: dict[str, tuple[str, ...]] = {
    "overworld_kit": ("tree", "stone", "ore:iron", "gravel", "structure", "chest", "lava", "bed", "death"),
    "portal": ("lava", "obsidian", "structure:ruined_portal", "gravel", "water", "chest", "portal", "death"),
    "nether_search": ("structure:bastion", "structure:fortress", "warped_forest", "mob:piglin", "portal", "ore:gold", "death"),
    "pearls": ("mob:piglin", "structure:bastion", "warped_forest", "mob:enderman", "portal", "ore:gold", "chest", "death"),
    "fortress": ("structure:fortress", "spawner", "portal", "structure:bastion", "death"),
    "exit_locate": ("portal", "structure:fortress", "structure:bastion", "death"),
    "stronghold": ("stronghold", "portal", "structure:village", "bed", "death"),
    "end_arrival": ("portal", "death"),
    "dragon": ("portal", "bed", "death"),
}
DEFAULT_RELEVANT: tuple[str, ...] = (
    "tree", "stone", "ore:iron", "gravel", "lava", "obsidian", "structure", "chest", "mob:enderman", "mob:piglin", "warped_forest",
    "portal", "bed", "death", "stronghold", "spawner",
)  # water / sand / cave / biomes are left to the detail view
LANDMARK_FAMILY = {
    "ow_portal": "portal", "nether_portal": "portal", "portal": "portal", "ruined_portal": "structure:ruined_portal",
    "bed_spawn": "bed", "world_spawn": "spawn", "bank_chest": "chest", "spare_kit_chest": "chest", "death_point": "death",
    "village": "structure:village", "shipwreck": "structure:shipwreck", "bastion": "structure:bastion", "fortress": "structure:fortress",
    "lava_pool": "lava", "warped_forest": "warped_forest", "stronghold_estimate": "stronghold", "stronghold_entrance": "stronghold", "portal_room": "stronghold",
}


def _family(kind: str) -> str:
    """tree:oak -> tree, mob:piglin -> mob:piglin, structure:village -> structure:village, biome:x -> biome."""
    if kind.startswith(("tree", "biome")):
        return kind.split(":", 1)[0]
    return kind


def _relevant(kind: str, fam: str, rel: Sequence[str]) -> bool:
    for r in rel:
        if kind == r or fam == r or kind.startswith(r + ":") or fam.startswith(r + ":"):
            return True
    return False

ASCII_LEGEND = (
    "@ you, P portal, H bed, C chest, X died, # blocked, L lava, v drop, ~ water, I iron ore, O ore, T tree, S stone, "
    "G gravel/sand, c cave, V structure, m hostile, e enderman, p piglin, w warped forest, o visited, . unknown"
)


class SpatialConfig(BaseModel):
    """Knobs of the spatial memory (``CommanderConfig.spatial``)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    cell_blocks: int = Field(4, ge=1, le=32)
    sample_blocks: float = Field(2.0, gt=0.0, le=16.0)
    sample_s: float = Field(1.0, gt=0.0, le=10.0)
    trail_max: int = Field(8000, ge=200, le=200_000)  # per dimension; older samples are thinned 2:1
    dt_cap_s: float = Field(5.0, gt=0.0)  # IGT seconds credited to a cell per observation at most
    teleport_blocks: float = Field(24.0, gt=4.0)  # a jump this large in < 3 s breaks the trail
    min_confidence: float = Field(0.5, ge=0.0, le=1.0)
    sighting_range_blocks: float = Field(64.0, gt=0.0)  # detections / spots further than this are ignored
    frontier_range_blocks: float = Field(48.0, gt=4.0)
    frontier_near_blocks: float = Field(12.0, gt=0.0)  # lava / drop / death / repeated blocks this close make a sector unsafe
    seen_radius_cells: int = Field(2, ge=0, le=8)  # cells this close to the path count as explored (the agent saw them)
    loop_window_s: float = Field(60.0, gt=5.0)
    loop_min_path_blocks: float = Field(20.0, gt=0.0)
    loop_max_radius_blocks: float = Field(8.0, gt=0.0)
    loop_crossings: float = Field(3.0, ge=1.0)  # path >= crossings x the area's diameter
    loop_min_since_progress_s: float = Field(30.0, ge=0.0)  # no "oscillating" while progress is this recent (gathering moves back and forth)
    # stuck_area: tuned on saved attempts (rsg/worldmodel/spatial_replay.py; docs/DECISIONS.md "spatial memory: compact MAP + loop tuning")
    stuck_after_s: float = Field(60.0, gt=0.0)  # IGT without milestone / exit-gate progress (was 90)
    stuck_window_s: float = Field(300.0, gt=0.0)
    stuck_radius_blocks: float = Field(16.0, gt=0.0)
    stuck_min_path_blocks: float = Field(16.0, gt=0.0)  # was 30: slow shuffling under a canopy covers ~15-30 blocks a minute
    loop_cooldown_s: float = Field(90.0, ge=0.0)
    ascii_cells: int = Field(15, ge=7, le=41)  # 15 x 4 blocks = 60 blocks across; ~225 map tokens
    save_every_s: float = Field(60.0, ge=0.0)  # IGT seconds between evidence saves (0: only at the end)
    max_resource_lines: int = Field(6, ge=0, le=20)


# -- geometry ---------------------------------------------------------------------------------------------------
def dim_key(dim: Any) -> str:
    """``minecraft:the_nether`` / ``Dimension.NETHER`` -> ``the_nether``."""
    v = getattr(dim, "value", dim)
    s = str(v or "overworld")
    return s.split(":", 1)[1] if ":" in s else s


def bearing(fx: float, fz: float, tx: float, tz: float) -> float:
    """F3 yaw from (fx, fz) toward (tx, tz): 0 = south (+Z), 90 = west (-X)."""
    return math.degrees(math.atan2(-(tx - fx), tz - fz))


def direction(yaw: float) -> tuple[float, float]:
    r = math.radians(yaw)
    return -math.sin(r), math.cos(r)


def wrap(yaw: float) -> float:
    return ((yaw + 180.0) % 360.0) - 180.0


def sector_of(yaw: float) -> int:
    return int(((yaw % 360.0) + 11.25) // 22.5) % SECTORS


def sector_yaw(i: int) -> float:
    y = wrap(i * 22.5)
    return 180.0 if y == -180.0 else y


def _yk(yaw: float) -> int:
    return int(round(yaw)) % 360


def compass(yaw: float) -> str:
    return SECTOR_NAMES[sector_of(yaw)]


def overworld_to_nether(x: float, z: float) -> tuple[float, float]:
    return x / 8.0, z / 8.0


def nether_to_overworld(x: float, z: float) -> tuple[float, float]:
    return x * 8.0, z * 8.0


def map_point(x: float, z: float, src: str, dst: str) -> tuple[float, float] | None:
    """The point in ``dst`` linked to (x, z) in ``src`` by the Nether's 1:8 scale (None for the End)."""
    s, d = dim_key(src), dim_key(dst)
    if s == d:
        return x, z
    if s == "overworld" and d == "the_nether":
        return overworld_to_nether(x, z)
    if s == "the_nether" and d == "overworld":
        return nether_to_overworld(x, z)
    return None


# -- resource / flag normalisation -------------------------------------------------------------------------------
WOODS = ("oak", "birch", "spruce", "jungle", "acacia", "dark_oak", "crimson", "warped")


def resource_kind(raw: str | None) -> str | None:
    """A block id, detector class or spotter label -> a resource kind (None when not a resource).

    ``minecraft:oak_log`` / ``block.minecraft.birch_log`` / ``tree_trunk/oak`` -> ``tree:oak``;
    ``iron_ore`` / ``ore/iron`` -> ``ore:iron``; ``entity.minecraft.piglin`` -> ``mob:piglin``;
    ``structure.bastion`` / ``structure/village`` -> ``structure:bastion`` / ``structure:village``.
    """
    if not raw:
        return None
    s = str(raw).lower().strip()
    s = s.split(" (", 1)[0].split(" ", 1)[0]
    for pre in ("minecraft:", "block.minecraft.", "entity.minecraft.", "item.minecraft.", "hazard.", "biome.minecraft.", "biome."):
        if s.startswith(pre):
            s = s[len(pre):]
    sub = None
    if "/" in s:
        s, sub = s.split("/", 1)
    if s.startswith("structure."):
        return f"structure:{s.split('.', 1)[1].split('.', 1)[0]}"
    if s == "structure":
        return f"structure:{sub}" if sub else "structure"
    if s == "tree_trunk":
        return f"tree:{sub}" if sub in WOODS else "tree"
    if s.endswith(("_log", "_wood")) or s.endswith("_stem"):
        w = s.rsplit("_", 1)[0].removeprefix("stripped_")
        if w in ("crimson",):
            return "crimson_forest"
        if w in ("warped",):
            return "warped_forest"
        return f"tree:{w}" if w in WOODS else "tree"
    if s == "ore":
        return f"ore:{sub}" if sub else "ore"
    if s.endswith("_ore"):
        base = s[: -len("_ore")]
        if base == "nether_gold":
            return "ore:gold"
        if base == "nether_quartz":
            return "ore:quartz"
        return f"ore:{base}"
    if s in ("stone", "andesite", "diorite", "granite", "cobblestone"):
        return "stone"
    if s in ("gravel",):
        return "gravel"
    if s in ("sand", "red_sand"):
        return "sand"
    if s in ("lava",):
        return "lava"
    if s in ("water",):
        return "water"
    if s in ("cave_opening", "cave"):
        return "cave"
    if s in ("obsidian", "crying_obsidian"):
        return "obsidian"
    if s in ("chest", "barrel"):
        return "chest"
    if s in ("warped_nylium", "warped_wart_block", "warped_forest"):
        return "warped_forest"
    if s in ("crimson_nylium", "crimson_forest"):
        return "crimson_forest"
    if s in ("gilded_blackstone", "polished_blackstone_bricks"):
        return "structure:bastion"
    if s in ("nether_bricks", "nether_brick_fence", "spawner"):
        return "structure:fortress" if s != "spawner" else "spawner"
    if s in ("soul_sand_valley", "basalt_deltas", "nether_wastes"):
        return f"biome:{s}"
    if s == "mob":
        s = sub or ""
        if not s:
            return None
    if s in ("enderman", "piglin"):
        return f"mob:{s}"
    if s in ("village", "ruined_portal", "shipwreck", "desert_pyramid", "desert_temple", "bastion", "fortress", "igloo", "jungle_temple"):
        return f"structure:{s}"
    return None


def hostile(raw: str | None) -> bool:
    if not raw:
        return False
    s = str(raw).lower()
    for pre in ("entity.minecraft.", "minecraft:"):
        s = s.removeprefix(pre)
    if s.startswith("mob/"):
        s = s[4:]
    return s.split(".", 1)[0].split(" ", 1)[0] in HOSTILE


def biome_kind(biome: str | None) -> str | None:
    if not biome:
        return None
    b = dim_key(biome)
    if b == "warped_forest":
        return "warped_forest"
    if b == "crimson_forest":
        return "crimson_forest"
    if b in ("soul_sand_valley", "basalt_deltas", "nether_wastes"):
        return f"biome:{b}"
    return None


OUTCOME_FLAGS: tuple[tuple[tuple[str, ...], str, bool], ...] = (
    # (reason suffixes, flag, ahead?) -- "ahead" marks the cell in front of the player
    (("fell",), "fell", False),
    (("water_ahead",), "water", True),
    (("lava_ahead", "lava_exposed", "lava_sea_y"), "lava", True),
    (("drop_ahead", "void_ahead"), "drop", True),
    (("blocked", "travel_blocked", "unreachable", "no_progress", "overhead_blocked", "no_support", "unbreakable", "unbreakable_blocks", "target_occluded"), "blocked", True),
    (("death",), "died", False),
)


def outcome_flag(reason: str | None) -> tuple[str, bool] | None:
    if not reason:
        return None
    r = str(reason).split(".", 1)[-1]
    for suffixes, flag, ahead in OUTCOME_FLAGS:
        if r in suffixes:
            return flag, ahead
    return None


# -- records -------------------------------------------------------------------------------------------------------
@dataclass
class Sighting:
    count: int = 0
    first_s: float = 0.0
    last_s: float = 0.0
    x: float = 0.0
    z: float = 0.0
    y: float | None = None
    approx: bool = True
    source: str = ""

    def to_json(self) -> list[Any]:
        return [self.count, round(self.first_s, 1), round(self.last_s, 1), round(self.x, 1), round(self.z, 1), None if self.y is None else round(self.y, 1), int(self.approx), self.source]

    @classmethod
    def from_json(cls, a: Sequence[Any]) -> "Sighting":
        return cls(int(a[0]), float(a[1]), float(a[2]), float(a[3]), float(a[4]), None if a[5] is None else float(a[5]), bool(a[6]), str(a[7]))


@dataclass
class Cell:
    visits: int = 0
    samples: int = 0
    time_s: float = 0.0
    first_s: float | None = None
    last_s: float | None = None
    y_min: float | None = None
    y_max: float | None = None
    flags: dict[str, int] = field(default_factory=dict)
    res: dict[str, Sighting] = field(default_factory=dict)
    biome: str | None = None
    failures: list[str] = field(default_factory=list)

    @property
    def visited(self) -> bool:
        return self.samples > 0 or self.visits > 0

    def flag(self, name: str) -> int:
        return self.flags.get(name, 0)

    def dead_end(self) -> str | None:
        """Why this cell should not be planned into again (None when it is fine)."""
        if self.flag("died"):
            return "died here"
        if self.flag("blocked") >= 2:
            return f"blocked x{self.flag('blocked')}"
        if len(self.failures) >= 2:
            return f"failed x{len(self.failures)}"
        if self.flag("blocked") and self.failures:
            return "blocked + failed"
        return None

    def hazard(self) -> str | None:
        for f in ("lava", "drop", "died"):
            if self.flag(f):
                return f
        return None

    def to_json(self) -> dict[str, Any]:
        d: dict[str, Any] = {"v": self.visits, "n": self.samples, "t": round(self.time_s, 1)}
        if self.first_s is not None:
            d["s"] = [round(self.first_s, 1), round(self.last_s if self.last_s is not None else self.first_s, 1)]
        if self.y_min is not None:
            d["y"] = [round(self.y_min, 1), round(self.y_max if self.y_max is not None else self.y_min, 1)]
        if self.flags:
            d["f"] = dict(self.flags)
        if self.res:
            d["r"] = {k: s.to_json() for k, s in self.res.items()}
        if self.biome:
            d["b"] = self.biome
        if self.failures:
            d["x"] = list(self.failures)
        return d

    @classmethod
    def from_json(cls, d: Mapping[str, Any]) -> "Cell":
        c = cls(visits=int(d.get("v", 0)), samples=int(d.get("n", 0)), time_s=float(d.get("t", 0.0)))
        if "s" in d:
            c.first_s, c.last_s = float(d["s"][0]), float(d["s"][1])
        if "y" in d:
            c.y_min, c.y_max = float(d["y"][0]), float(d["y"][1])
        c.flags = {str(k): int(v) for k, v in (d.get("f") or {}).items()}
        c.res = {str(k): Sighting.from_json(v) for k, v in (d.get("r") or {}).items()}
        c.biome = d.get("b")
        c.failures = [str(x) for x in d.get("x") or ()]
        return c


@dataclass
class SpatialLandmark:
    kind: str
    x: float
    y: float | None
    z: float
    dim: str
    source: str = "spatial"  # spatial (own transit / death) | coords (CoordinateBook entry)
    t: float = 0.0
    ref: str | None = None  # CoordinateBook entry id

    def to_json(self) -> dict[str, Any]:
        return {"kind": self.kind, "x": round(self.x, 1), "y": None if self.y is None else round(self.y, 1), "z": round(self.z, 1), "dim": self.dim, "source": self.source, "t": round(self.t, 1), "ref": self.ref}

    @classmethod
    def from_json(cls, d: Mapping[str, Any]) -> "SpatialLandmark":
        return cls(str(d["kind"]), float(d["x"]), None if d.get("y") is None else float(d["y"]), float(d["z"]), str(d["dim"]), str(d.get("source", "spatial")), float(d.get("t", 0.0)), d.get("ref"))


@dataclass
class LoopWarning:
    kind: str  # oscillating | stuck_area
    detail: str
    center: tuple[float, float]
    radius: float
    cells: int
    path: float
    t: float
    dim: str

    def to_json(self) -> dict[str, Any]:
        return {"kind": self.kind, "detail": self.detail, "center": [round(self.center[0], 1), round(self.center[1], 1)], "radius": round(self.radius, 1), "cells": self.cells, "path": round(self.path, 1), "t": round(self.t, 1), "dim": self.dim}


@dataclass
class Frontier:
    yaw: float
    name: str
    explored: float  # fraction of the ray samples in visited cells (0 = all new)
    score: float  # lower is better
    blocked: str | None = None
    penalties: tuple[str, ...] = ()


@dataclass
class DimMap:
    cells: dict[tuple[int, int], Cell] = field(default_factory=dict)
    trail: list[tuple[float, float, float, float]] = field(default_factory=list)  # (t, x, y, z)
    breaks: list[int] = field(default_factory=list)  # trail indices that start a new segment
    origin: tuple[float, float] | None = None
    # probe stops (t, x, z, kind): where a look-round probe ran ("nether_probe" = nether.structure_search's
    # turn-round + counter, "survey" = an 8-view look round). The coded search policy counts a probe's
    # sight radius as searched for the targets that probe can see (rsg/worldmodel/search_policy.py).
    probes: list[tuple[float, float, float, str]] = field(default_factory=list)


# -- the memory -------------------------------------------------------------------------------------------------
class SpatialMemory:
    def __init__(self, config: SpatialConfig | None = None) -> None:
        self.cfg = config or SpatialConfig()
        self.dims: dict[str, DimMap] = {}
        self.landmarks: list[SpatialLandmark] = []
        self.warnings: list[LoopWarning] = []
        self.deaths: list[dict[str, Any]] = []
        # the coded search policy's bookkeeping per "<target>@<dim>" (SearchState or its JSON); owned by
        # rsg/worldmodel/search_policy.py, persisted here so a later call (or a reloaded map) continues it
        self.searches: dict[str, Any] = {}
        self.stats: dict[str, int] = {"observations": 0, "refused": 0, "samples": 0, "sightings": 0, "outcomes": 0, "spots": 0, "transits": 0}
        # current state
        self.dim: str | None = None
        self.pos: tuple[float, float, float] | None = None
        self.t: float = 0.0
        self.yaw: float | None = None
        self._last_obs_t: float | None = None
        self._cur_cell: tuple[str, tuple[int, int]] | None = None
        self._dead = False
        self._break_next = False  # the next position starts a new trail segment (death, reload)
        self._last_seq: int | None = None
        self._last_warning: LoopWarning | None = None
        self._spot_sig: Any = None

    # -- basic access --------------------------------------------------------------------------------------------
    def grid(self, dim: str | None = None) -> DimMap:
        k = dim_key(dim or self.dim or "overworld")
        m = self.dims.get(k)
        if m is None:
            m = self.dims[k] = DimMap()
        return m

    def cell_of(self, x: float, z: float) -> tuple[int, int]:
        c = self.cfg.cell_blocks
        return math.floor(x / c), math.floor(z / c)

    def cell_center(self, cell: tuple[int, int]) -> tuple[float, float]:
        c = self.cfg.cell_blocks
        return (cell[0] + 0.5) * c, (cell[1] + 0.5) * c

    def cell(self, dim: str | None, x: float, z: float, *, create: bool = True) -> Cell | None:
        g = self.grid(dim)
        k = self.cell_of(x, z)
        c = g.cells.get(k)
        if c is None and create:
            c = g.cells[k] = Cell()
        return c

    # -- feeding: positions --------------------------------------------------------------------------------------
    def observe_position(self, t: float, x: float, y: float, z: float, dim: Any, *, yaw: float | None = None) -> None:
        """One F3 position at IGT ``t`` seconds (the trail, visits, time spent, y range, transits)."""
        d = dim_key(dim)
        self.stats["observations"] += 1
        if yaw is not None:
            self.yaw = float(yaw)
        prev_dim, prev_pos, prev_t = self.dim, self.pos, self._last_obs_t
        g = self.grid(d)
        if g.origin is None:
            g.origin = (x, z)
        new_segment = False
        if prev_dim is not None and prev_dim != d and prev_pos is not None:
            new_segment = True
            if not self._dead:
                self._transit(prev_dim, prev_pos, d, (x, y, z), t)
        elif prev_pos is not None and prev_t is not None and prev_dim == d:
            jump = math.hypot(x - prev_pos[0], z - prev_pos[2])
            if jump > self.cfg.teleport_blocks and (t - prev_t) < 3.0:
                new_segment = True
            elif prev_pos[1] - y >= 4.0 and (t - prev_t) <= 3.0:
                # a fall of 4+ blocks: the edge cell is a drop, the landing cell saw a fall
                self.mark(d, prev_pos[0], prev_pos[2], "drop", t=t)
                self.mark(d, x, z, "fell", t=t)
        if self._dead or self._break_next:
            new_segment = True
            self._dead = self._break_next = False
        # time spent
        if prev_t is not None and prev_dim == d and prev_pos is not None and not new_segment:
            dt = max(0.0, min(self.cfg.dt_cap_s, t - prev_t))
            pc = self.cell(d, prev_pos[0], prev_pos[2])
            assert pc is not None
            pc.time_s += dt
        self.dim, self.pos, self.t, self._last_obs_t = d, (x, y, z), t, t
        key = self.cell_of(x, z)
        c = self.cell(d, x, z)
        assert c is not None
        if self._cur_cell != (d, key):
            c.visits += 1
            self._cur_cell = (d, key)
        if c.first_s is None:
            c.first_s = t
        c.last_s = t
        c.y_min = y if c.y_min is None else min(c.y_min, y)
        c.y_max = y if c.y_max is None else max(c.y_max, y)
        self._sample(g, t, x, y, z, new_segment)

    def _sample(self, g: DimMap, t: float, x: float, y: float, z: float, new_segment: bool) -> None:
        tr = g.trail
        if tr and not new_segment:
            lt, lx, ly, lz = tr[-1]
            moved = math.hypot(x - lx, z - lz)
            if moved < self.cfg.sample_blocks and not (t - lt >= self.cfg.sample_s and moved >= 0.5) and abs(y - ly) < 2.0:
                return  # standing (nearly) still: the last sample stands for it
        if new_segment and tr:
            g.breaks.append(len(tr))
        tr.append((t, x, y, z))
        self.stats["samples"] += 1
        c = self.cell(None if not self.dim else self.dim, x, z)
        if c is not None:
            c.samples += 1
        if len(tr) > self.cfg.trail_max:
            self._thin(g)

    def _thin(self, g: DimMap) -> None:
        """Drop every other sample of the older half (keeps segment starts)."""
        half = len(g.trail) // 2
        keep_breaks = set(g.breaks)
        new: list[tuple[float, float, float, float]] = []
        new_breaks: list[int] = []
        for i, s in enumerate(g.trail):
            if i < half and i % 2 == 1 and i not in keep_breaks:
                continue
            if i in keep_breaks:
                new_breaks.append(len(new))
            new.append(s)
        g.trail, g.breaks = new, new_breaks

    def _transit(self, src: str, sp: tuple[float, float, float], dst: str, dp: tuple[float, float, float], t: float) -> None:
        self.stats["transits"] += 1
        a = SpatialLandmark("portal", sp[0], sp[1], sp[2], src, "spatial", t)
        b = SpatialLandmark("portal", dp[0], dp[1], dp[2], dst, "spatial", t)
        for lm in (a, b):
            if not any(l.kind == "portal" and l.dim == lm.dim and math.hypot(l.x - lm.x, l.z - lm.z) < 8.0 for l in self.landmarks):
                self.landmarks.append(lm)

    # -- feeding: marks and sightings ------------------------------------------------------------------------------
    def mark(self, dim: Any, x: float, z: float, flag: str, *, n: int = 1, t: float | None = None) -> None:
        c = self.cell(dim_key(dim) if dim is not None else None, x, z)
        assert c is not None
        c.flags[flag] = c.flags.get(flag, 0) + n
        if c.first_s is None and t is not None:
            c.first_s = c.last_s = t

    def sight(self, dim: Any, x: float, z: float, kind: str, *, t: float, y: float | None = None, approx: bool = True, source: str = "") -> None:
        c = self.cell(dim_key(dim) if dim is not None else None, x, z)
        assert c is not None
        s = c.res.get(kind)
        if s is None:
            s = c.res[kind] = Sighting(0, t, t, x, z, y, approx, source)
        s.count += 1
        s.last_s = t
        if s.approx and not approx:
            s.x, s.z, s.y, s.approx, s.source = x, z, y, False, source
        self.stats["sightings"] += 1

    def sight_at_bearing(self, kind: str | None, yaw: float, dist: float | None, *, t: float, source: str, flag: str | None = None) -> bool:
        """A sighting along an absolute yaw from the current position (approximate)."""
        if self.pos is None or dist is None or not math.isfinite(dist) or dist <= 0 or dist > self.cfg.sighting_range_blocks:
            return False
        dx, dz = direction(yaw)
        x, z = self.pos[0] + dx * dist, self.pos[2] + dz * dist
        if kind:
            self.sight(self.dim, x, z, kind, t=t, approx=True, source=source)
        if flag:
            self.mark(self.dim, x, z, flag, t=t)
        return True

    def ahead(self, blocks: float | None = None) -> tuple[float, float] | None:
        if self.pos is None:
            return None
        if self.yaw is None:
            return self.pos[0], self.pos[2]
        dx, dz = direction(self.yaw)
        b = self.cfg.cell_blocks if blocks is None else blocks
        return self.pos[0] + dx * b, self.pos[2] + dz * b

    def on_outcome(self, reason: str | None, *, t: float | None = None) -> str | None:
        """Mark the flag a skill outcome implies (``motor.blocked`` -> the cell ahead is blocked)."""
        f = outcome_flag(reason)
        if f is None or self.pos is None:
            return None
        flag, is_ahead = f
        self.stats["outcomes"] += 1
        p = self.ahead() if is_ahead else (self.pos[0], self.pos[2])
        if p is None:
            return None
        self.mark(self.dim, p[0], p[1], flag, t=self.t if t is None else t)
        return flag

    def on_death(self, *, t: float | None = None, cause: str = "") -> None:
        if self._dead:
            return
        self._dead = True
        self._break_next = True
        if self.pos is None:
            return
        tt = self.t if t is None else t
        self.mark(self.dim, self.pos[0], self.pos[2], "died", t=tt)
        self.deaths.append({"t": round(tt, 1), "dim": self.dim, "x": round(self.pos[0], 1), "y": round(self.pos[1], 1), "z": round(self.pos[2], 1), "cause": cause[:60]})
        self.landmarks.append(SpatialLandmark("death_point", self.pos[0], self.pos[1], self.pos[2], self.dim or "overworld", "spatial", tt))

    def note_failure(self, label: str, *, x: float | None = None, z: float | None = None, dim: Any = None) -> None:
        """Link a Commander failure (``skill/reason``) to the cell where it happened."""
        if x is None or z is None:
            if self.pos is None:
                return
            x, z = self.pos[0], self.pos[2]
        c = self.cell(dim_key(dim) if dim is not None else None, x, z)
        assert c is not None
        c.failures.append(label[:60])
        del c.failures[:-4]

    def sync_landmarks(self, entries: Iterable[Any]) -> int:
        """Mirror CoordinateBook entries (perception provenance only; retired ones dropped)."""
        seen: set[str] = set()
        added = 0
        for e in entries:
            eid = getattr(e, "entry_id", None)
            prov = str(getattr(getattr(e, "provenance", None), "value", getattr(e, "provenance", "")))
            status = str(getattr(getattr(e, "status", None), "value", getattr(e, "status", "")))
            kind = str(getattr(getattr(e, "kind", None), "value", getattr(e, "kind", "")))
            pos = getattr(e, "pos", None)
            if eid is None or pos is None or prov in FORBIDDEN_PROVENANCES or status == "retired" or kind not in LANDMARK_KINDS:
                continue
            seen.add(eid)
            dim = dim_key(getattr(e, "dimension", None))
            cur = next((l for l in self.landmarks if l.ref == eid), None)
            if cur is None:
                self.landmarks.append(SpatialLandmark(kind, float(pos.x), float(pos.y), float(pos.z), dim, "coords", self.t, eid))
                added += 1
            else:
                cur.x, cur.y, cur.z, cur.kind = float(pos.x), float(pos.y), float(pos.z), kind
        self.landmarks = [l for l in self.landmarks if l.source != "coords" or l.ref in seen]
        return added

    # -- feeding: a WorldView --------------------------------------------------------------------------------------
    @staticmethod
    def _allowed(r: Any, min_conf: float = 0.0) -> Any:
        """The reading's value when it is known, confident enough and not privileged."""
        if r is None or not getattr(r, "known", False):
            return None
        prov = str(getattr(getattr(r, "provenance", None), "value", getattr(r, "provenance", "")))
        if prov in FORBIDDEN_PROVENANCES:
            return None
        if float(getattr(r, "confidence", 1.0)) < min_conf:
            return None
        return r.value

    def observe_view(self, view: Any) -> bool:
        """Feed one WorldView (deduplicated by ``seq``). False when nothing usable was in it."""
        seq = getattr(view, "seq", None)
        if seq is not None and seq == self._last_seq:
            return False
        self._last_seq = seq
        try:
            t = float(view.clock.igt_ticks) / TICKS_PER_SECOND
        except Exception:  # noqa: BLE001
            t = self.t
        pr = getattr(view, "position", None)
        prov = str(getattr(getattr(pr, "provenance", None), "value", "")) if pr is not None else ""
        if prov in FORBIDDEN_PROVENANCES:
            self.stats["refused"] += 1
            return False
        death = self._allowed(getattr(view, "death", None))
        if death is not None and getattr(death, "dead", False):
            cause = getattr(getattr(death, "cause", None), "value", "") or ""
            self.on_death(t=t, cause=str(cause))
            return True
        pos = self._allowed(pr, self.cfg.min_confidence)
        dim = self._allowed(getattr(view, "dimension", None))
        fac = self._allowed(getattr(view, "facing", None))
        if pos is None:
            return False
        if dim is None:
            dim = self.dim or "overworld"
        self.observe_position(t, float(pos.x), float(pos.y), float(pos.z), dim, yaw=None if fac is None else float(fac.yaw))
        d = self.dim
        hud = self._allowed(getattr(view, "hud", None))
        if hud is not None:
            if getattr(hud, "underwater", None):
                self.mark(d, pos.x, pos.z, "water", t=t)
            if getattr(hud, "in_lava_overlay", None):
                self.mark(d, pos.x, pos.z, "lava", t=t)
        f3 = self._allowed(getattr(view, "f3", None))
        if f3 is not None:
            self._feed_f3(f3, t)
        hz = self._allowed(getattr(view, "hazards", None))
        for h in hz or ():
            self._feed_hazard(h, fac, t)
        dets = self._allowed(getattr(view, "detections", None))
        for det in dets or ():
            self._feed_detection(det, fac, t)
        return True

    def _feed_f3(self, f3: Any, t: float) -> None:
        if self.pos is None:
            return
        biome = getattr(f3, "biome", None)
        if biome:
            c = self.cell(self.dim, self.pos[0], self.pos[2])
            assert c is not None
            c.biome = dim_key(biome)
            bk = biome_kind(biome)
            if bk:
                self.sight(self.dim, self.pos[0], self.pos[2], bk, t=t, y=self.pos[1], approx=False, source="f3_biome")
        tb = getattr(f3, "targeted_block", None)
        kind = resource_kind(getattr(f3, "targeted_block_id", None))
        if tb is not None and kind is not None and math.hypot(tb.x + 0.5 - self.pos[0], tb.z + 0.5 - self.pos[2]) <= 8.0:
            self.sight(self.dim, tb.x + 0.5, tb.z + 0.5, kind, t=t, y=float(tb.y), approx=False, source="f3_target")
        fl = getattr(f3, "targeted_fluid", None)
        fid = str(getattr(f3, "targeted_fluid_id", "") or "")
        if fl is not None and ("lava" in fid or "water" in fid):
            self.sight(self.dim, fl.x + 0.5, fl.z + 0.5, "lava" if "lava" in fid else "water", t=t, y=float(fl.y), approx=False, source="f3_fluid")

    def _abs_yaw(self, obj: Any, fac: Any) -> float | None:
        wy = getattr(obj, "world_yaw", None)
        if wy is not None:
            return float(wy)
        off = getattr(obj, "yaw_offset_deg", None)
        if off is None or fac is None:
            return None
        return float(fac.yaw) + float(off)

    def _feed_hazard(self, h: Any, fac: Any, t: float) -> None:
        if float(getattr(h, "confidence", 0.0)) < self.cfg.min_confidence:
            return
        kind = str(getattr(getattr(h, "kind", None), "value", getattr(h, "kind", "")))
        flag = {"lava": "lava", "drop": "drop", "void": "drop", "water": "water", "magma": "lava", "fire": None}.get(kind)
        if flag is None:
            return
        p = getattr(h, "position", None)
        if p is not None:
            here = self.pos or (p.x, p.y, p.z)
            if math.hypot(p.x - here[0], p.z - here[2]) <= self.cfg.sighting_range_blocks:
                self.mark(self.dim, p.x, p.z, flag, t=t)
                if flag == "lava":
                    self.sight(self.dim, p.x, p.z, "lava", t=t, y=float(p.y), approx=False, source="hazard")
            return
        yaw = self._abs_yaw(h, fac)
        dist = getattr(h, "distance_est", None)
        if yaw is not None and dist is not None:
            self.sight_at_bearing("lava" if flag == "lava" else None, yaw, float(dist), t=t, source="hazard", flag=flag)

    def _feed_detection(self, det: Any, fac: Any, t: float) -> None:
        conf = float(getattr(det, "confidence", 0.0))
        if conf < self.cfg.min_confidence:
            return
        cls = str(getattr(det, "cls", ""))
        kind = resource_kind(cls)
        danger = hostile(cls)
        if kind is None and not danger:
            return
        yaw = self._abs_yaw(det, fac)
        dist = getattr(det, "distance_est", None)
        if yaw is None or dist is None:
            return
        self.sight_at_bearing(kind, yaw, float(dist), t=t, source="detector", flag="mob" if danger else None)

    def observe_spotter(self, spotter: Any, *, t: float | None = None) -> int:
        """Feed the vision spotter's latest answered targets once (approximate cells)."""
        if spotter is None or self.pos is None:
            return 0
        tt = self.t if t is None else t
        res = getattr(spotter, "last", None)
        targets: list[tuple[str, float | None, float | None]] = []
        sig: Any = None
        if res is not None and getattr(res, "targets", None) is not None and hasattr(res, "status"):
            if not getattr(res, "answered", True):
                return 0
            sig = ("res", id(res), getattr(res, "frame_ids", None))
            for tg in res.targets:
                cls = str(getattr(getattr(tg, "cls", None), "value", getattr(tg, "cls", "")))
                sub = getattr(tg, "subtype", None)
                w = getattr(tg, "world", None)
                targets.append((cls + (f"/{sub}" if sub else ""), None if w is None else float(w.yaw), getattr(tg, "distance_blocks", None)))
        else:
            fn = getattr(spotter, "latest_targets", None)
            try:
                got = list(fn()) if callable(fn) else []
            except Exception:  # noqa: BLE001
                got = []
            for d in got:
                if not isinstance(d, Mapping):
                    continue
                label = str(d.get("label") or "")
                yaw = d.get("world_yaw")
                if yaw is None and "look yaw " in label:
                    try:
                        yaw = float(label.split("look yaw ", 1)[1].split(",", 1)[0].split(")", 1)[0])
                    except ValueError:
                        yaw = None
                targets.append((label.split(" (", 1)[0], yaw, d.get("distance")))
            sig = ("list", tuple((a, None if b is None else round(b), None if c is None else round(float(c))) for a, b, c in targets))
        if sig is None or sig == self._spot_sig or not targets:
            return 0
        self._spot_sig = sig
        n = 0
        for label, yaw, dist in targets:
            if yaw is None or dist is None:
                continue
            base = label.split("/", 1)[0]
            kind = resource_kind(label)
            flag = "drop" if base in ("pit", "cliff_edge") else "water" if base == "water" else "lava" if base == "lava" else "cave" if base == "cave_opening" else "mob" if hostile(label) else None
            if kind is None and flag is None:
                continue
            if self.sight_at_bearing(kind, float(yaw), float(dist), t=tt, source="spotter", flag=flag):
                n += 1
        self.stats["spots"] += n
        return n

    # -- derived views ------------------------------------------------------------------------------------------
    def visited_cells(self, dim: str | None = None) -> list[tuple[tuple[int, int], Cell]]:
        return [(k, c) for k, c in self.grid(dim).cells.items() if c.visited]

    def frontier(self, x: float | None = None, z: float | None = None, dim: str | None = None, *, heading: float | None = None) -> list[Frontier]:
        """All 16 bearings from (x, z), best first: least explored along the ray, not blocked."""
        if x is None or z is None:
            if self.pos is None:
                return []
            x, z = self.pos[0], self.pos[2]
        g = self.grid(dim)
        cb = self.cfg.cell_blocks
        rng = self.cfg.frontier_range_blocks
        near = self.cfg.frontier_near_blocks
        out: list[Frontier] = []
        org = g.origin
        here = self.cell_of(x, z)
        # "seen" = within ``seen_radius_cells`` of a visited cell (the agent sees around its path)
        sr = self.cfg.seen_radius_cells
        reach = int(rng // cb) + sr + 2
        seen_cells: set[tuple[int, int]] = set()
        for k, c in g.cells.items():
            if c.visited and abs(k[0] - here[0]) <= reach and abs(k[1] - here[1]) <= reach:
                for ax in range(-sr, sr + 1):
                    for az in range(-sr, sr + 1):
                        seen_cells.add((k[0] + ax, k[1] + az))
        for i in range(SECTORS):
            yaw = sector_yaw(i)
            n = v = 0
            blocked: str | None = None
            pen: list[str] = []
            penalty = 0.0
            done: set[tuple[int, int]] = set()
            for off in (0.0, -7.0, 7.0):  # the centre ray first: only it can make the bearing unsafe
                dx, dz = direction(yaw + off)
                d = cb * 0.75
                while d <= rng:
                    k = self.cell_of(x + dx * d, z + dz * d)
                    d += cb * 0.75
                    if k in done or k == here:
                        continue
                    done.add(k)
                    n += 1
                    if k in seen_cells:
                        v += 1
                    c = g.cells.get(k)
                    if c is None:
                        continue
                    dist = math.hypot((k[0] + 0.5) * cb - x, (k[1] + 0.5) * cb - z)
                    hz = c.hazard()
                    de = c.dead_end()
                    if dist <= near and off == 0.0 and blocked is None and (hz or de or c.flag("blocked")):
                        blocked = f"{hz or de or 'blocked'} {dist:.0f}b"
                    elif hz or de:
                        if f"{hz or de}" not in pen:
                            pen.append(f"{hz or de}")
                        penalty += 0.15
                    elif c.flag("blocked"):
                        penalty += 0.1
                    if c.flag("water") and dist <= near:
                        penalty += 0.1
                        if "water" not in pen:
                            pen.append("water")
                    if c.failures:
                        penalty += 0.1
            frac = v / n if n else 0.0
            score = frac + min(1.0, penalty)
            if heading is not None:
                score += 0.05 * (abs(wrap(yaw - heading)) / 180.0)  # tie-break: keep going roughly the same way
            if org is not None and (abs(x - org[0]) + abs(z - org[1])) > cb:
                score += 0.05 * (abs(wrap(yaw - bearing(org[0], org[1], x, z))) / 180.0)  # tie-break: outward
            out.append(Frontier(yaw, SECTOR_NAMES[i], frac, score + (10.0 if blocked else 0.0), blocked, tuple(pen)))
        out.sort(key=lambda f: f.score)
        return out

    def frontier_yaw(self, x: float | None = None, z: float | None = None, dim: str | None = None, *, heading: float | None = None) -> float | None:
        fs = self.frontier(x, z, dim, heading=heading)
        return fs[0].yaw if fs and fs[0].blocked is None else None

    def best_cardinal(self, x: float, z: float, dim: str | None = None, *, exclude: Iterable[float] = (), heading: float | None = None) -> float | None:
        """The best of the four cardinal yaws (0, 90, 180, -90) by frontier score (None when all are blocked)."""
        ex = {_yk(e) for e in exclude}
        fs = {_yk(f.yaw): f for f in self.frontier(x, z, dim, heading=heading)}
        cands = [fs[_yk(c)] for c in (0, 90, 180, -90) if _yk(c) in fs and _yk(c) not in ex]
        cands = [f for f in cands if f.blocked is None]
        if not cands:
            return None
        return min(cands, key=lambda f: f.score).yaw

    def dead_ends(self, x: float | None = None, z: float | None = None, dim: str | None = None, *, limit: int = 4) -> list[tuple[float, float, str, float, float]]:
        """Nearest dead-end / hazard cells: (cx, cz, reason, distance, yaw)."""
        if x is None or z is None:
            if self.pos is None:
                return []
            x, z = self.pos[0], self.pos[2]
        out = []
        for k, c in self.grid(dim).cells.items():
            r = c.dead_end() or c.hazard()
            if r is None:
                continue
            cx, cz = self.cell_center(k)
            out.append((cx, cz, r, math.hypot(cx - x, cz - z), bearing(x, z, cx, cz)))
        out.sort(key=lambda a: a[3])
        return out[:limit]

    def is_dead_end(self, x: float, z: float, dim: str | None = None) -> str | None:
        c = self.grid(dim).cells.get(self.cell_of(x, z))
        return None if c is None else c.dead_end()

    def window(self, since: float, dim: str | None = None) -> list[tuple[float, float, float, float]]:
        """Trail samples of the current segment with t >= since, led by the last sample before ``since``
        (standing still adds no samples, so without it a window would look shorter than it is)."""
        g = self.grid(dim)
        start = g.breaks[-1] if g.breaks else 0
        out = []
        prev = None
        for s in g.trail[start:]:
            if s[0] >= since:
                if prev is not None and not out:
                    out.append(prev)
                out.append(s)
            else:
                prev = s
        if self.pos is not None and (not out or out[-1][0] < self.t) and dim_key(dim or self.dim) == self.dim and self.t >= since:
            out.append((self.t, self.pos[0], self.pos[1], self.pos[2]))
        return out

    @staticmethod
    def _geometry(samples: Sequence[tuple[float, float, float, float]]) -> tuple[float, tuple[float, float], float]:
        path = sum(math.hypot(b[1] - a[1], b[3] - a[3]) for a, b in zip(samples, samples[1:]))
        cx = sum(s[1] for s in samples) / len(samples)
        cz = sum(s[3] for s in samples) / len(samples)
        radius = max(math.hypot(s[1] - cx, s[3] - cz) for s in samples)
        return path, (cx, cz), radius

    @staticmethod
    def _local_suffix(samples: Sequence[tuple[float, float, float, float]], max_radius: float) -> list[tuple[float, float, float, float]]:
        """The longest recent run of samples whose bounding box fits a circle of ``max_radius``."""
        out: list[tuple[float, float, float, float]] = []
        x0 = x1 = z0 = z1 = None
        for smp in reversed(samples):
            nx0 = smp[1] if x0 is None else min(x0, smp[1])
            nx1 = smp[1] if x1 is None else max(x1, smp[1])
            nz0 = smp[3] if z0 is None else min(z0, smp[3])
            nz1 = smp[3] if z1 is None else max(z1, smp[3])
            if math.hypot(nx1 - nx0, nz1 - nz0) / 2.0 > max_radius:
                break
            x0, x1, z0, z1 = nx0, nx1, nz0, nz1
            out.append(smp)
        out.reverse()
        return out

    def revisit_ratio(self, window_s: float = 120.0, dim: str | None = None) -> float:
        """Share of cell entries in the window that went back into a cell already entered."""
        ss = self.window(self.t - window_s, dim)
        seq: list[tuple[int, int]] = []
        for s in ss:
            k = self.cell_of(s[1], s[3])
            if not seq or seq[-1] != k:
                seq.append(k)
        if len(seq) < 2:
            return 0.0
        seen: set[tuple[int, int]] = set()
        rev = 0
        for k in seq:
            if k in seen:
                rev += 1
            seen.add(k)
        return rev / len(seq)

    def check_loop(self, *, since_progress_s: float | None = None, now: float | None = None) -> LoopWarning | None:
        """LOOP / STUCK detection on the current segment of the trail (None when fine or cooling down).

        * ``oscillating``: in the last ``loop_window_s`` the path is >= ``loop_min_path_blocks`` and
          crosses an area of radius <= ``loop_max_radius_blocks`` at least ``loop_crossings`` times
          (not while the last progress is < ``loop_min_since_progress_s`` old: harvesting a tree
          cluster moves back and forth too);
        * ``stuck_area``: no milestone / exit-gate progress for ``stuck_after_s`` while the whole
          path since then stayed inside ``stuck_radius_blocks`` (and moved >= ``stuck_min_path_blocks``).
        """
        if self.pos is None or self.dim is None:
            return None
        t = self.t if now is None else now
        cfg = self.cfg
        lw = self._last_warning
        if lw is not None and lw.dim == self.dim:
            away = math.hypot(self.pos[0] - lw.center[0], self.pos[2] - lw.center[1])
            if t - lw.t < cfg.loop_cooldown_s and away <= 2 * lw.radius + 8.0:
                return None
        warn: LoopWarning | None = None
        recent_progress = since_progress_s is not None and since_progress_s < cfg.loop_min_since_progress_s
        ss = [] if recent_progress else self._local_suffix(self.window(t - cfg.loop_window_s), cfg.loop_max_radius_blocks)
        if len(ss) >= 4:
            path, ctr, radius = self._geometry(ss)
            if path >= cfg.loop_min_path_blocks and path >= cfg.loop_crossings * max(2.0, 2 * radius):
                cells = len({self.cell_of(s[1], s[3]) for s in ss})
                span = t - ss[0][0]
                warn = LoopWarning("oscillating", f"oscillating: {path:.0f} blocks in {span:.0f}s within {radius:.0f} blocks of ({ctr[0]:.0f}, {ctr[1]:.0f}), {cells} cells, revisit {self.revisit_ratio(max(10.0, span)):.2f}", ctr, radius, cells, path, t, self.dim)
        if warn is None and since_progress_s is not None and since_progress_s >= cfg.stuck_after_s:
            win = min(since_progress_s, cfg.stuck_window_s)
            ss = self._local_suffix(self.window(t - win), cfg.stuck_radius_blocks)
            if len(ss) >= 4 and t - ss[0][0] >= min(win, cfg.stuck_after_s) - 1e-6:
                path, ctr, radius = self._geometry(ss)
                if path >= cfg.stuck_min_path_blocks and path >= 2.0 * max(2.0, 2 * radius):
                    cells = len({self.cell_of(s[1], s[3]) for s in ss})
                    warn = LoopWarning("stuck_area", f"stuck: no progress for {since_progress_s:.0f}s; {path:.0f} blocks walked within {radius:.0f} blocks of ({ctr[0]:.0f}, {ctr[1]:.0f}), {cells} cells", ctr, radius, cells, path, t, self.dim)
        if warn is not None:
            self._last_warning = warn
            self.warnings.append(warn)
            del self.warnings[:-50]
        return warn

    def active_warning(self, max_age_s: float = 120.0) -> LoopWarning | None:
        w = self._last_warning
        if w is None or w.dim != self.dim or self.t - w.t > max_age_s:
            return None
        return w

    def nearest_resources(self, x: float | None = None, z: float | None = None, dim: str | None = None) -> dict[str, tuple[float, float, Sighting]]:
        """kind -> (distance, yaw, sighting) of the nearest known sighting of each kind."""
        if x is None or z is None:
            if self.pos is None:
                return {}
            x, z = self.pos[0], self.pos[2]
        best: dict[str, tuple[float, float, Sighting]] = {}
        for c in self.grid(dim).cells.values():
            for kind, s in c.res.items():
                d = math.hypot(s.x - x, s.z - z)
                if kind not in best or d < best[kind][0]:
                    best[kind] = (d, bearing(x, z, s.x, s.z), s)
        return best

    def landmarks_in(self, dim: str | None = None) -> list[SpatialLandmark]:
        d = dim_key(dim or self.dim or "overworld")
        return [l for l in self.landmarks if l.dim == d]

    def route_back(self, tx: float, tz: float, *, dim: str | None = None, spacing: float = 8.0) -> list[tuple[float, float]]:
        """Waypoints from here back to (tx, tz) along the trail (loops cut), ending at the target.

        Uses the samples of the current segment from the one nearest the target to now; when the
        trail never came near the target (> 24 blocks), the route is the straight line."""
        if self.pos is None:
            return [(tx, tz)]
        g = self.grid(dim)
        start = g.breaks[-1] if g.breaks else 0
        seg = g.trail[start:]
        if not seg:
            return [(tx, tz)]
        i0 = min(range(len(seg)), key=lambda i: math.hypot(seg[i][1] - tx, seg[i][3] - tz))
        if math.hypot(seg[i0][1] - tx, seg[i0][3] - tz) > 24.0:
            return [(tx, tz)]
        pts = [(s[1], s[3]) for s in reversed(seg[i0:])]
        pts.insert(0, (self.pos[0], self.pos[2]))
        # cut loops: jump ahead to the furthest later point that comes back within 3 blocks
        out: list[tuple[float, float]] = []
        i = 0
        while i < len(pts):
            p = pts[i]
            out.append(p)
            j = max((k for k in range(i + 1, len(pts)) if math.hypot(pts[k][0] - p[0], pts[k][1] - p[1]) <= 3.0), default=i)
            i = j + 1
        # thin to ``spacing``
        thin = [out[0]]
        for p in out[1:]:
            if math.hypot(p[0] - thin[-1][0], p[1] - thin[-1][1]) >= spacing:
                thin.append(p)
        if math.hypot(thin[-1][0] - tx, thin[-1][1] - tz) > 0.5:
            thin.append((tx, tz))
        return thin[1:] if len(thin) > 1 else thin

    @staticmethod
    def path_length(points: Sequence[tuple[float, float]], start: tuple[float, float] | None = None) -> float:
        pts = ([start] if start is not None else []) + list(points)
        return sum(math.hypot(b[0] - a[0], b[1] - a[1]) for a, b in zip(pts, pts[1:]))

    # -- rendering ------------------------------------------------------------------------------------------------
    def _cell_char(self, k: tuple[int, int], c: Cell | None, lm_cells: Mapping[tuple[int, int], str]) -> str:
        if k in lm_cells:
            return lm_cells[k]
        if c is None:
            return "."
        if c.flag("died"):
            return "X"
        if c.flag("lava") or "lava" in c.res:
            return "L"
        if c.dead_end() or c.flag("blocked") >= 1:
            return "#"
        if c.flag("drop") or c.flag("fell"):
            return "v"
        r = c.res
        if "ore:iron" in r:
            return "I"
        if any(k2.startswith("ore") for k2 in r):
            return "O"
        if any(k2.startswith("structure") for k2 in r):
            return "V"
        if "warped_forest" in r:
            return "w"
        if "mob:enderman" in r:
            return "e"
        if "mob:piglin" in r:
            return "p"
        if c.flag("mob"):
            return "m"
        if any(k2.startswith("tree") for k2 in r):
            return "T"
        if "stone" in r:
            return "S"
        if "gravel" in r or "sand" in r:
            return "G"
        if "cave" in r or c.flag("cave"):
            return "c"
        if c.flag("water") or "water" in r:
            return "~"
        if c.visited:
            return "o"
        return "."

    def ascii_map(self, x: float | None = None, z: float | None = None, dim: str | None = None, *, n: int | None = None) -> list[str]:
        """``n`` x ``n`` cells centred on (x, z): north (-Z) up, east (+X) right, ``@`` = you."""
        if x is None or z is None:
            if self.pos is None:
                return []
            x, z = self.pos[0], self.pos[2]
        n = n or self.cfg.ascii_cells
        if n % 2 == 0:
            n += 1
        h = n // 2
        g = self.grid(dim)
        ck = self.cell_of(x, z)
        lm_cells: dict[tuple[int, int], str] = {}
        for lm in self.landmarks_in(dim):
            ch = "P" if "portal" in lm.kind else "H" if lm.kind in ("bed_spawn", "world_spawn") else "C" if "chest" in lm.kind else "X" if lm.kind == "death_point" else "V"
            lm_cells.setdefault(self.cell_of(lm.x, lm.z), ch)
        rows = []
        for dz in range(-h, h + 1):
            row = []
            for dx in range(-h, h + 1):
                k = (ck[0] + dx, ck[1] + dz)
                row.append("@" if k == ck else self._cell_char(k, g.cells.get(k), lm_cells))
            rows.append("".join(row))
        return rows

    # -- the compact MAP (every packet; <= ~120 tokens) ---------------------------------------------------------------
    def sector_extent(self, dim: str | None = None, *, sectors: int = SECTORS) -> list[float]:
        """Explored radius (blocks) from the dimension's origin per bearing sector (index 0 = yaw 0 = south,
        increasing with F3 yaw; 16 sectors = ``SECTOR_NAMES``, 8 = ``SECTOR8``)."""
        g = self.grid(dim)
        out = [0.0] * sectors
        if g.origin is None:
            return out
        ox, oz = g.origin
        width = 360.0 / sectors
        for k, c in self.visited_cells(dim):
            cx, cz = self.cell_center(k)
            d = math.hypot(cx - ox, cz - oz)
            if d < self.cfg.cell_blocks:
                continue
            s = int(((bearing(ox, oz, cx, cz) % 360.0) + width / 2) // width) % sectors
            out[s] = max(out[s], d)
        return out

    def sector_extent8(self, dim: str | None = None) -> list[float]:
        """Explored radius (blocks) from the dimension's origin per 8 compass sectors (``SECTOR8``)."""
        return self.sector_extent(dim, sectors=8)

    def candidates(self, phase: str | None = None, *, x: float | None = None, z: float | None = None) -> list[tuple[str, str, float, float, bool, float, float]]:
        """Relevant known resources and landmarks, nearest first, one per family:
        (family, label, x, z, approx, distance, yaw). ``phase`` picks the relevant families."""
        if x is None or z is None:
            if self.pos is None:
                return []
            x, z = self.pos[0], self.pos[2]
        rel = PHASE_RELEVANT.get(str(phase or ""), DEFAULT_RELEVANT)
        cands: list[tuple[str, str, float, float, bool, float, float]] = []
        for kind, (d, yw, s) in self.nearest_resources(x, z).items():
            fam = _family(kind)
            if _relevant(kind, fam, rel):
                cands.append((fam, kind, s.x, s.z, s.approx, d, yw))
        for lm in self.landmarks:
            fam = LANDMARK_FAMILY.get(lm.kind, lm.kind)
            if not _relevant(lm.kind, fam, rel):
                continue
            if lm.dim == self.dim:
                lx, lz, label = lm.x, lm.z, lm.kind
            elif "portal" in lm.kind and self.dim is not None:
                mp = map_point(lm.x, lm.z, lm.dim, self.dim)
                if mp is None:
                    continue
                lx, lz, label = mp[0], mp[1], f"{'OW' if lm.dim == 'overworld' else 'Nether'} portal maps to"
            else:
                continue
            d = math.hypot(lx - x, lz - z)
            cands.append((fam, label, lx, lz, False, d, bearing(x, z, lx, lz)))
        cands.sort(key=lambda c: c[5])
        out: list[tuple[str, str, float, float, bool, float, float]] = []
        seen: set[str] = set()
        for c in cands:
            if c[0] in seen:
                continue
            seen.add(c[0])
            out.append(c)
        return out

    def compact_lines(self, *, now: float | None = None, phase: str | None = None, near: int = 3) -> list[str]:
        """The per-decision MAP lines: position + explored extent (8 sectors), frontier / unsafe
        bearings, the nearest ``near`` relevant resources / landmarks, and a one-line loop flag."""
        if self.pos is None or self.dim is None:
            return ["unknown (no F3 position yet)"]
        x, y, z = self.pos
        t = self.t if now is None else now
        g = self.grid()
        ext = self.sector_extent8()
        ex = " ".join(f"{SECTOR8[j]}{ext[j]:.0f}" for j in range(8) if ext[j] > 0)
        line1 = f"@ {self.dim} ({x:.0f},{y:.0f},{z:.0f}); explored(b) from ({g.origin[0]:.0f},{g.origin[1]:.0f}): " + (ex + (" rest 0" if ex.count(" ") < 7 else "") if ex else "none yet") if g.origin is not None else f"@ {self.dim} ({x:.0f},{y:.0f},{z:.0f})"
        lines = [line1]
        fs = self.frontier(heading=self.yaw)
        good: list[Frontier] = []
        for f in fs:
            if f.blocked is None and len(good) < 2 and not any(abs(wrap(f.yaw - o.yaw)) < 30.0 for o in good):
                good.append(f)
        bl = [f for f in fs if f.blocked is not None][:2]
        parts = []
        if good:
            parts.append("frontier (F3 yaw, 0=S 90=W) " + ", ".join(f"yaw {f.yaw:.0f} {100 * (1 - f.explored):.0f}%new" for f in good))
        if bl:
            parts.append("unsafe " + ", ".join(f"yaw {f.yaw:.0f} {f.blocked}" for f in bl))
        if parts:
            lines.append("; ".join(parts))
        cs = self.candidates(phase)[:near]
        if cs:
            lines.append("near: " + "; ".join(f"{lab} ({cx:.0f},{cz:.0f}){'~' if ap else ''} {d:.0f}b yaw {yw:.0f}" for _f, lab, cx, cz, ap, d, yw in cs))
        w = self.active_warning()
        if w is not None:
            lines.append(f"LOOP {w.kind} {max(0.0, t - w.t):.0f}s ago: {w.path:.0f}b within {w.radius:.0f}b of ({w.center[0]:.0f},{w.center[1]:.0f}); change target/area")
        return lines

    def map_text(self, *, ascii_map: bool = False, now: float | None = None, phase: str | None = None) -> str:
        """The MAP section for the Commander packet.

        Default: the compact view (``compact_lines``, <= ~120 tokens). ``ascii_map=True`` (a loop /
        stall replan or an explicit request) adds the detail lines (16-sector extents, dead ends,
        routes back, portal links, all nearest kinds) and the ASCII top-down map."""
        lines = self.compact_lines(now=now, phase=phase)
        if not ascii_map or self.pos is None or self.dim is None:
            return "\n".join(lines)
        return "\n".join(lines + ["-- detail (shown on loop / stall / request) --"] + self.detail_lines(now=now, ascii_map=True))

    def detail_lines(self, *, now: float | None = None, ascii_map: bool = True) -> list[str]:
        """The long MAP view (loop / stall replans, explicit requests, offline review)."""
        if self.pos is None or self.dim is None:
            return ["unknown (no F3 position recorded yet)"]
        x, y, z = self.pos
        t = self.t if now is None else now
        g = self.grid()
        cb = self.cfg.cell_blocks
        vis = self.visited_cells()
        lines = [
            f"(code-kept memory of F3 positions you passed; {cb}-block cells; yaw 0=S 90=W 180=N -90=E; ~ = placed from a sighting's distance estimate)",
            f"here: {self.dim} ({x:.0f}, {y:.0f}, {z:.0f}); {len(vis)} cells visited here; revisit ratio (120s) {self.revisit_ratio(120.0):.2f}",
        ]
        ext = self.sector_extent()
        if g.origin is not None and any(ext):
            nz = [i for i in range(SECTORS) if ext[i] > 0]
            lines.append(f"explored blocks by bearing from first point ({g.origin[0]:.0f}, {g.origin[1]:.0f}): " + " ".join(f"{SECTOR_NAMES[i]}{ext[i]:.0f}" for i in nz) + (" (others 0)" if len(nz) < SECTORS else ""))
        fs = self.frontier(heading=self.yaw)
        pen = [f for f in fs if f.blocked is None and f.penalties][:3]
        if pen:
            lines.append("hazards beyond safe bearings: " + "; ".join(f"yaw {f.yaw:.0f} {f.name} ({', '.join(f.penalties[:2])})" for f in pen))
        bl = [f for f in fs if f.blocked is not None]
        if len(bl) > 2:
            lines.append("all unsafe bearings (do not walk): " + "; ".join(f"yaw {f.yaw:.0f} {f.name} ({f.blocked})" for f in sorted(bl, key=lambda f: f.yaw)[:6]))
        w = self.active_warning()
        if w is not None:
            lines.append(f"loop detail: {w.detail}")
        de = self.dead_ends(limit=3)
        if de:
            lines.append("dead ends / hazards: " + "; ".join(f"({cx:.0f}, {cz:.0f}) {r} {d:.0f}b yaw {yw:.0f}" for cx, cz, r, d, yw in de))
        nr = self.nearest_resources()
        if nr and self.cfg.max_resource_lines:

            def prio(k: str) -> int:
                for i, p in enumerate(RESOURCE_PRIORITY):
                    if k == p or k.startswith(p + ":") or (p.endswith(":") and k.startswith(p)):
                        return i
                return len(RESOURCE_PRIORITY)

            # one entry per family (tree:oak and tree:birch -> the nearest tree), nearest first within priority
            fam: dict[str, tuple[str, tuple[float, float, Sighting]]] = {}
            for k, v in nr.items():
                f = k.split(":", 1)[0] if k.startswith(("tree", "mob", "biome")) else k
                if f not in fam or v[0] < fam[f][1][0]:
                    fam[f] = (k, v)
            rows = sorted(fam.values(), key=lambda kv: (prio(kv[0]), kv[1][0]))[: self.cfg.max_resource_lines]
            lines.append("nearest seen: " + "; ".join(f"{k} ({s.x:.0f}, {s.z:.0f}){'~' if s.approx else ''} {d:.0f}b yaw {yw:.0f} {max(0.0, t - s.last_s):.0f}s ago" for k, (d, yw, s) in rows))
        rl = []
        for lm in self.landmarks_in():
            if lm.kind not in ROUTE_KINDS:
                continue
            d = math.hypot(lm.x - x, lm.z - z)
            wps = self.route_back(lm.x, lm.z)
            along = self.path_length(wps, (x, z))
            rl.append((d, f"{lm.kind} ({lm.x:.0f}, {lm.z:.0f}) {d:.0f}b yaw {bearing(x, z, lm.x, lm.z):.0f}" + (f" (trail {along:.0f}b, first waypoint ({wps[0][0]:.0f}, {wps[0][1]:.0f}))" if len(wps) > 1 else "")))
        if rl:
            lines.append("routes back: " + "; ".join(s for _d, s in sorted(rl)[:2]))
        links = []
        for lm in self.landmarks:
            if "portal" not in lm.kind or lm.dim == self.dim:
                continue
            mp = map_point(lm.x, lm.z, lm.dim, self.dim)
            if mp is None:
                continue
            links.append((math.hypot(mp[0] - x, mp[1] - z), f"{lm.dim} portal ({lm.x:.0f}, {lm.z:.0f}) -> here ({mp[0]:.0f}, {mp[1]:.0f}) {math.hypot(mp[0] - x, mp[1] - z):.0f}b yaw {bearing(x, z, mp[0], mp[1]):.0f}"))
        if links:
            lines.append("portal links (Nether = Overworld / 8): " + "; ".join(s for _d, s in sorted(links)[:2]))
        if ascii_map:
            rows = self.ascii_map()
            lines.append(f"top-down map, {len(rows)}x{len(rows)} cells of {cb} blocks, north (-Z) up, east (+X) right:")
            lines += rows
            used = set("".join(rows))
            lines.append("legend: " + ", ".join(e for e in ASCII_LEGEND.split(", ") if e[:1] in used))
        return lines

    # -- coverage (APIs for a coded search policy: chunk / region / sector sweeps) -------------------------------------
    def seen_cells(self, dim: str | None = None) -> set[tuple[int, int]]:
        """Cells visited or within ``seen_radius_cells`` of a visited cell (the agent saw them)."""
        sr = self.cfg.seen_radius_cells
        out: set[tuple[int, int]] = set()
        for k, c in self.grid(dim).cells.items():
            if c.visited:
                for ax in range(-sr, sr + 1):
                    for az in range(-sr, sr + 1):
                        out.add((k[0] + ax, k[1] + az))
        return out

    def chunk_coverage(self, dim: str | None = None, *, chunk_blocks: int = 16) -> dict[tuple[int, int], float]:
        """chunk (cx, cz) -> fraction of its area in seen cells (only chunks with some coverage).

        ``chunk_blocks`` 16 = Minecraft chunks; pass 432 for Nether structure regions (27 chunks,
        at most one fortress / bastion each) or 512 for overworld region files."""
        cb = self.cfg.cell_blocks
        per = max(1, chunk_blocks // cb) ** 2 if chunk_blocks >= cb else 1
        counts: dict[tuple[int, int], int] = {}
        for k in self.seen_cells(dim):
            ck = (math.floor(k[0] * cb / chunk_blocks), math.floor(k[1] * cb / chunk_blocks))
            counts[ck] = counts.get(ck, 0) + 1
        return {k: min(1.0, n / per) for k, n in counts.items()}

    def covered_chunks(self, dim: str | None = None, *, min_frac: float = 0.5, chunk_blocks: int = 16) -> set[tuple[int, int]]:
        """Chunks (or regions) already searched: seen fraction >= ``min_frac``. A search policy never re-searches these."""
        return {k for k, f in self.chunk_coverage(dim, chunk_blocks=chunk_blocks).items() if f >= min_frac}

    def sector_coverage(self, radius: float, x: float | None = None, z: float | None = None, dim: str | None = None, *, sectors: int = 8) -> list[float]:
        """Seen fraction of the disc of ``radius`` around (x, z) per bearing sector (index 0 = yaw 0 = south,
        then clockwise in F3 yaw: 1 = SW/WSW ..., as ``sector_of`` for 16). The expanding-sweep input."""
        if x is None or z is None:
            if self.pos is None:
                return [0.0] * sectors
            x, z = self.pos[0], self.pos[2]
        cb = self.cfg.cell_blocks
        seen = self.seen_cells(dim)
        tot = [0] * sectors
        hit = [0] * sectors
        r = int(radius // cb) + 1
        c0 = self.cell_of(x, z)
        width = 360.0 / sectors
        for ax in range(-r, r + 1):
            for az in range(-r, r + 1):
                k = (c0[0] + ax, c0[1] + az)
                cx, cz = self.cell_center(k)
                d = math.hypot(cx - x, cz - z)
                if d > radius or d < cb:
                    continue
                s = int(((bearing(x, z, cx, cz) % 360.0) + width / 2) // width) % sectors
                tot[s] += 1
                if k in seen:
                    hit[s] += 1
        return [hit[i] / tot[i] if tot[i] else 0.0 for i in range(sectors)]

    def record_probe(self, kind: str, x: float | None = None, z: float | None = None, *, t: float | None = None, dim: Any = None) -> bool:
        """Record a probe stop (default: here). False without a position."""
        if x is None or z is None:
            if self.pos is None:
                return False
            x, z = self.pos[0], self.pos[2]
        g = self.grid(dim_key(dim) if dim is not None else None)
        g.probes.append((self.t if t is None else float(t), float(x), float(z), str(kind)))
        del g.probes[:-2000]
        return True

    def probes_in(self, dim: str | None = None, kinds: Iterable[str] | None = None) -> list[tuple[float, float, float, str]]:
        ks = None if kinds is None else set(kinds)
        return [p for p in self.grid(dim).probes if ks is None or p[3] in ks]

    # -- persistence -------------------------------------------------------------------------------------------
    def to_json(self) -> dict[str, Any]:
        dims = {}
        for k, g in self.dims.items():
            dims[k] = {
                "origin": None if g.origin is None else [round(g.origin[0], 1), round(g.origin[1], 1)],
                "cells": {f"{a},{b}": c.to_json() for (a, b), c in g.cells.items()},
                "trail": [[round(s[0], 1), round(s[1], 1), round(s[2], 1), round(s[3], 1)] for s in g.trail],
                "breaks": list(g.breaks),
            }
            if g.probes:
                dims[k]["probes"] = [[round(p[0], 1), round(p[1], 1), round(p[2], 1), p[3]] for p in g.probes]
        out = {
            "version": SCHEMA_VERSION,
            "config": self.cfg.model_dump(),
            "state": {"dim": self.dim, "pos": None if self.pos is None else [round(v, 2) for v in self.pos], "t": round(self.t, 1), "yaw": self.yaw},
            "dims": dims,
            "landmarks": [l.to_json() for l in self.landmarks],
            "warnings": [w.to_json() for w in self.warnings],
            "deaths": list(self.deaths),
            "stats": dict(self.stats),
        }
        if self.searches:
            out["searches"] = {k: (v.to_json() if hasattr(v, "to_json") else v) for k, v in self.searches.items()}
        return out

    @classmethod
    def from_json(cls, data: Mapping[str, Any], config: SpatialConfig | None = None) -> "SpatialMemory":
        cfg = config or SpatialConfig.model_validate(data.get("config") or {})
        m = cls(cfg)
        for k, d in (data.get("dims") or {}).items():
            g = m.dims[k] = DimMap()
            o = d.get("origin")
            g.origin = None if o is None else (float(o[0]), float(o[1]))
            for ck, cd in (d.get("cells") or {}).items():
                a, b = ck.split(",")
                g.cells[(int(a), int(b))] = Cell.from_json(cd)
            g.trail = [(float(s[0]), float(s[1]), float(s[2]), float(s[3])) for s in d.get("trail") or ()]
            g.breaks = [int(i) for i in d.get("breaks") or ()]
            g.probes = [(float(p[0]), float(p[1]), float(p[2]), str(p[3])) for p in d.get("probes") or ()]
        m.searches = dict(data.get("searches") or {})  # raw JSON; search_policy.state_for() rebuilds the state
        m.landmarks = [SpatialLandmark.from_json(l) for l in data.get("landmarks") or ()]
        m.warnings = [LoopWarning(w["kind"], w["detail"], (float(w["center"][0]), float(w["center"][1])), float(w["radius"]), int(w["cells"]), float(w["path"]), float(w["t"]), str(w["dim"])) for w in data.get("warnings") or ()]
        m.deaths = list(data.get("deaths") or ())
        m._last_warning = m.warnings[-1] if m.warnings else None
        st = data.get("state") or {}
        m.dim = st.get("dim")
        p = st.get("pos")
        m.pos = None if p is None else (float(p[0]), float(p[1]), float(p[2]))
        m.t = float(st.get("t") or 0.0)
        m.yaw = st.get("yaw")
        m._last_obs_t = None  # a reloaded map starts a new trail segment on the next position
        m._break_next = True  # a reloaded map starts a new trail segment (not a death, not a transit)
        for k2, v in (data.get("stats") or {}).items():
            m.stats[str(k2)] = int(v)
        return m

    def save(self, out_dir: Path | str, *, png: bool = True, name: str = "spatial") -> tuple[Path, Path | None]:
        d = Path(out_dir)
        d.mkdir(parents=True, exist_ok=True)
        jp = d / f"{name}.json"
        tmp = jp.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(self.to_json(), separators=(",", ":")), encoding="utf-8")
        tmp.replace(jp)
        pp = None
        if png:
            try:
                pp = render_png(self, d / f"{name}.png")
            except Exception:  # noqa: BLE001 - the picture is for humans; the JSON is the record
                pp = None
        return jp, pp

    @classmethod
    def load(cls, path: Path | str, config: SpatialConfig | None = None) -> "SpatialMemory":
        return cls.from_json(json.loads(Path(path).read_text(encoding="utf-8")), config)


# -- the PNG ------------------------------------------------------------------------------------------------------
COLORS_BGR = {
    "unknown": (40, 40, 40),
    "visited": (120, 120, 120),
    "water": (200, 120, 40),
    "lava": (0, 90, 255),
    "blocked": (60, 60, 200),
    "drop": (160, 60, 160),
    "died": (0, 0, 255),
    "tree": (40, 160, 40),
    "ore": (180, 200, 230),
    "iron": (150, 190, 255),
    "stone": (170, 170, 170),
    "structure": (0, 220, 255),
    "mob": (40, 40, 160),
    "warped": (170, 170, 0),
    "trail": (255, 255, 255),
    "landmark": (255, 0, 255),
    "you": (0, 255, 0),
}


def _cell_color(c: Cell) -> tuple[int, int, int] | None:
    if c.flag("died"):
        return COLORS_BGR["died"]
    if c.flag("lava") or "lava" in c.res:
        return COLORS_BGR["lava"]
    if c.dead_end() or c.flag("blocked"):
        return COLORS_BGR["blocked"]
    if c.flag("drop") or c.flag("fell"):
        return COLORS_BGR["drop"]
    if "ore:iron" in c.res:
        return COLORS_BGR["iron"]
    if any(k.startswith("ore") for k in c.res):
        return COLORS_BGR["ore"]
    if any(k.startswith("structure") for k in c.res):
        return COLORS_BGR["structure"]
    if "warped_forest" in c.res:
        return COLORS_BGR["warped"]
    if c.flag("mob"):
        return COLORS_BGR["mob"]
    if any(k.startswith("tree") for k in c.res):
        return COLORS_BGR["tree"]
    if "stone" in c.res:
        return COLORS_BGR["stone"]
    if c.flag("water") or "water" in c.res:
        return COLORS_BGR["water"]
    if c.visited:
        v = min(1.0, c.time_s / 60.0)
        g = int(90 + 120 * v)
        return (g, g, g)
    return None


def render_png(mem: SpatialMemory, path: Path | str, *, px: int = 4, max_side: int = 900) -> Path | None:
    """A top-down picture per dimension (side by side): north up, east right."""
    import cv2
    import numpy as np

    panels = []
    for dk, g in mem.dims.items():
        if not g.cells:
            continue
        xs = [k[0] for k in g.cells]
        zs = [k[1] for k in g.cells]
        x0, x1, z0, z1 = min(xs) - 2, max(xs) + 2, min(zs) - 2, max(zs) + 2
        w, h = x1 - x0 + 1, z1 - z0 + 1
        s = max(1, min(max(px, 480 // max(w, h)), max_side // max(w, h)))  # at least ~480 px on the long side when it fits
        img = np.full((h * s + 16, w * s, 3), COLORS_BGR["unknown"], dtype=np.uint8)
        for (cx, cz), c in g.cells.items():
            col = _cell_color(c)
            if col is None:
                continue
            u, v = (cx - x0) * s, (cz - z0) * s + 16
            img[v : v + s, u : u + s] = col
        cb = mem.cfg.cell_blocks

        def uv(x: float, z: float) -> tuple[int, int]:
            return int((x / cb - x0) * s), int((z / cb - z0) * s) + 16

        brk = set(g.breaks)
        for i in range(1, len(g.trail)):
            if i in brk:
                continue
            a, b = g.trail[i - 1], g.trail[i]
            cv2.line(img, uv(a[1], a[3]), uv(b[1], b[3]), COLORS_BGR["trail"], 1)
        for lm in mem.landmarks:
            if lm.dim == dk:
                cv2.drawMarker(img, uv(lm.x, lm.z), COLORS_BGR["landmark"], cv2.MARKER_DIAMOND, max(6, 2 * s), 1)
        if mem.dim == dk and mem.pos is not None:
            cv2.circle(img, uv(mem.pos[0], mem.pos[2]), max(3, s), COLORS_BGR["you"], -1)
        cv2.putText(img, f"{dk} x[{x0 * cb},{(x1 + 1) * cb}] z[{z0 * cb},{(z1 + 1) * cb}] N up", (2, 12), cv2.FONT_HERSHEY_SIMPLEX, 0.35, (230, 230, 230), 1, cv2.LINE_AA)
        panels.append(img)
    if not panels:
        return None
    hmax = max(p.shape[0] for p in panels)
    padded = [np.vstack([p, np.zeros((hmax - p.shape[0], p.shape[1], 3), dtype=np.uint8)]) if p.shape[0] < hmax else p for p in panels]
    sep = np.full((hmax, 4, 3), 255, dtype=np.uint8)
    out = padded[0]
    for p in padded[1:]:
        out = np.hstack([out, sep, p])
    path = Path(path)
    cv2.imwrite(str(path), out)
    return path


# -- skill-facing helpers (coded exploration prefers unexplored, unblocked sectors) -------------------------------
EXTRAS_KEY = "worldmodel.spatial"
"""``SkillContext.extras`` key of the run's SpatialMemory (set only when ``commander.spatial_memory`` is on)."""


def from_extras(extras: Mapping[str, Any] | None) -> SpatialMemory | None:
    m = (extras or {}).get(EXTRAS_KEY) if extras is not None else None
    return m if isinstance(m, SpatialMemory) else None


def frontier_cardinal(extras: Mapping[str, Any] | None, x: float, z: float, *, heading: float | None = None, exclude: Iterable[float] = ()) -> float | None:
    """The cardinal yaw an explore / search skill should try first (None: no memory, or nothing better known).

    Returns None while the memory has seen too little of this area to prefer anything (all four
    cardinals equally new), so the skill keeps its own default."""
    m = from_extras(extras)
    if m is None or m.dim is None:
        return None
    try:
        fs = {_yk(f.yaw): f for f in m.frontier(x, z, heading=heading)}
        cards = [fs[_yk(c)] for c in (0, 90, 180, -90) if _yk(c) in fs]
        if cards and max(f.explored for f in cards) - min(f.explored for f in cards) < 0.05 and not any(f.blocked or f.penalties for f in cards):
            return None
        return m.best_cardinal(x, z, exclude=exclude, heading=heading)
    except Exception:  # noqa: BLE001 - advice only; a bug here must not fail a skill
        return None


def unsafe_bearing(extras: Mapping[str, Any] | None, x: float | None, z: float | None, yaw: float) -> str | None:
    """Why walking along ``yaw`` from (x, z) (default: the last position seen) is known to be unsafe
    (lava / drop / death / repeated blocks), else None."""
    m = from_extras(extras)
    if m is None or m.dim is None:
        return None
    try:
        s = sector_of(yaw)
        for f in m.frontier(x, z):
            if sector_of(f.yaw) == s:
                return f.blocked
    except Exception:  # noqa: BLE001
        return None
    return None


def explored_near(extras: Mapping[str, Any] | None, x: float, z: float, radius: float = 32.0) -> int:
    """Visited cells of the current dimension within ``radius`` of (x, z) (0 without a memory)."""
    m = from_extras(extras)
    if m is None or m.dim is None:
        return 0
    n = 0
    for k, c in m.grid().cells.items():
        if c.visited:
            cx, cz = m.cell_center(k)
            if math.hypot(cx - x, cz - z) <= radius:
                n += 1
    return n


def step_out_override(extras: Mapping[str, Any] | None, here: tuple[float, float], default_yaw: float, target: tuple[float, float], entry: tuple[float, float] | None = None) -> tuple[float, str] | None:
    """For a region step-out: a better cardinal yaw when the default one is known unsafe or lands in
    ground already explored (None: keep the default). Never points back at the entry."""
    m = from_extras(extras)
    if m is None or m.dim is None:
        return None
    why = unsafe_bearing(extras, here[0], here[1], default_yaw)
    if why is None and explored_near(extras, target[0], target[1], 48.0) == 0:
        return None
    ex = [default_yaw]
    if entry is not None and math.hypot(entry[0] - here[0], entry[1] - here[1]) > 8.0:
        b = bearing(here[0], here[1], entry[0], entry[1])
        ex.append(round(b / 90.0) * 90.0)
    fy = frontier_cardinal(extras, here[0], here[1], exclude=ex)
    if fy is None:
        return None
    return fy, (f"default heading unsafe ({why})" if why else "default target region already explored")


# -- the travelled path across restarts ---------------------------------------------------------------------------
ROUTE_DIMS = (("overworld", "Overworld"), ("the_nether", "Nether"), ("the_end", "End"))
Route = dict[str, list[list[tuple[float, float, float]]]]
"""Per dimension key, the path's segments (x, y, z), oldest first; a death, respawn or restart starts a segment."""


def trail_route(data: Mapping[str, Any]) -> Route:
    """The trail of a saved map (``spatial.json``) as segments per dimension, split at its breaks."""
    out: Route = {}
    for dim, g in (data.get("dims") or {}).items():
        trail = g.get("trail") or []
        cuts = sorted({0, *(int(i) for i in g.get("breaks") or () if 0 < int(i) < len(trail))})
        segs = [[(float(s[1]), float(s[2]), float(s[3])) for s in trail[a:b]] for a, b in zip(cuts, cuts[1:] + [len(trail)])]
        if any(segs):
            out[dim_key(dim)] = [s for s in segs if s]
    return out


def join_routes(*routes: Route, join_blocks: float = 8.0) -> Route:
    """Concatenate routes (oldest first); a segment starting within ``join_blocks`` of the last one's end continues it."""
    out: Route = {}
    for r in routes:
        for dim, segs in r.items():
            have = out.setdefault(dim, [])
            for s in segs:
                if have and have[-1] and math.dist(have[-1][-1], s[0]) <= join_blocks:
                    have[-1] = have[-1] + list(s[1:])
                else:
                    have.append(list(s))
    return out


def thin_route(route: Route, *, max_points: int = 48, spacing: float = 16.0) -> Route:
    """Keep a point every ``spacing`` blocks or more (each segment's ends always), widening the spacing until a
    dimension fits in ``max_points``; past that the oldest segments go. Whole blocks."""

    def thin(seg: list[tuple[float, float, float]], step: float) -> list[tuple[float, float, float]]:
        kept = [seg[0]]
        for p in seg[1:-1]:
            if math.dist(p, kept[-1]) >= step:
                kept.append(p)
        if len(seg) > 1:
            if len(kept) > 1 and math.dist(seg[-1], kept[-1]) < step / 2:
                kept.pop()
            kept.append(seg[-1])
        return kept

    out: Route = {}
    for dim, segs in route.items():
        step = spacing
        while True:
            t = [thin(s, step) for s in segs if s]
            if sum(map(len, t)) <= max_points or step > 4096:
                break
            step *= 1.5
        while len(t) > 1 and sum(map(len, t)) > max_points:
            t.pop(0)
        out[dim] = [[(float(round(x)), float(round(y)), float(round(z))) for x, y, z in s] for s in t]
    return out


def format_route(route: Route) -> str:
    """'Nether: -16 36 22 > -40 37 30 | -100 50 -20 > ...' per dimension, one line each ('|' = a break)."""
    lines = []
    for key, name in ROUTE_DIMS:
        segs = [s for s in route.get(key) or () if s]
        if segs:
            lines.append(f"{name}: " + " | ".join(" > ".join("%d %d %d" % p for p in s) for s in segs))
    return "\n".join(lines)


def parse_route(text: str) -> Route:
    """The inverse of :func:`format_route` (lines that are not a route are skipped)."""
    names = {name: key for key, name in ROUTE_DIMS}
    out: Route = {}
    for line in text.splitlines():
        name, _, rest = line.partition(": ")
        if name.strip() not in names:
            continue
        try:
            segs = [[tuple(float(v) for v in p.split()) for p in s.split(" > ")] for s in rest.split(" | ")]
        except ValueError:
            continue
        segs = [[p for p in s if len(p) == 3] for s in segs]
        out[names[name.strip()]] = [s for s in segs if s]  # type: ignore[misc]
    return out


def approx_tokens(text: str) -> int:
    """A conservative token estimate: ~3.5 chars per token for prose, 1 per char of map rows."""
    n = 0
    for line in text.splitlines():
        if line and set(line) <= set("@.oPHCX#Lv~IOTSGcVmepw"):
            n += len(line)
        else:
            n += math.ceil(len(line) / 3.5) + 1
    return n


def main(argv: Sequence[str] | None = None) -> int:
    """``python -m rsg.worldmodel.spatial <spatial.json> [--png out.png] [--dim overworld] [--at X,Z] [--cells 41]``."""
    import argparse

    ap = argparse.ArgumentParser(prog="python -m rsg.worldmodel.spatial", description="Render a saved spatial memory (spatial.json from an attempt's evidence dir).")
    ap.add_argument("path", help="spatial.json, or an attempt evidence directory containing it")
    ap.add_argument("--png", default=None, help="write a top-down PNG here")
    ap.add_argument("--dim", default=None, help="overworld | the_nether | the_end (default: the last dimension)")
    ap.add_argument("--at", default=None, help="centre X,Z (default: the last position)")
    ap.add_argument("--cells", type=int, default=41, help="ASCII map size in cells (odd)")
    ap.add_argument("--text", action="store_true", help="also print the MAP section as the Commander saw it")
    a = ap.parse_args(argv)
    p = Path(a.path)
    if p.is_dir():
        p = p / "spatial.json"
    mem = SpatialMemory.load(p)
    dim = a.dim or mem.dim or "overworld"
    if a.at:
        x, z = (float(v) for v in a.at.split(","))
    elif mem.pos is not None and dim_key(dim) == mem.dim:
        x, z = mem.pos[0], mem.pos[2]
    else:
        g = mem.grid(dim)
        x, z = g.origin if g.origin is not None else (0.0, 0.0)
    print(f"{p}: dims {sorted(mem.dims)}; landmarks {len(mem.landmarks)}; loop warnings {len(mem.warnings)}; deaths {len(mem.deaths)}; stats {mem.stats}")
    print(f"{dim_key(dim)} centred on ({x:.0f}, {z:.0f}); north up, east right")
    for row in mem.ascii_map(x, z, dim, n=a.cells):
        print(row)
    print("legend: " + ASCII_LEGEND)
    if a.text:
        print()
        print(mem.map_text(ascii_map=False))
    for w in mem.warnings[-5:]:
        print(f"warning t={w.t:.0f}s {w.kind}: {w.detail}")
    if a.png:
        out = render_png(mem, a.png)
        print(f"png: {out}")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())


__all__ = [
    "ASCII_LEGEND",
    "EXTRAS_KEY",
    "Cell",
    "DimMap",
    "Frontier",
    "LoopWarning",
    "PHASE_RELEVANT",
    "SECTOR8",
    "SECTOR_NAMES",
    "Sighting",
    "SpatialConfig",
    "SpatialLandmark",
    "SpatialMemory",
    "approx_tokens",
    "bearing",
    "compass",
    "dim_key",
    "direction",
    "explored_near",
    "from_extras",
    "frontier_cardinal",
    "hostile",
    "map_point",
    "nether_to_overworld",
    "outcome_flag",
    "overworld_to_nether",
    "render_png",
    "resource_kind",
    "sector_of",
    "step_out_override",
    "unsafe_bearing",
]

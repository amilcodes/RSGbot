"""Spawn anchors: fixed, audited start positions for the fresh-spawn segments (S1, S1b, the chop smoke).

Why (2026-10-07 16:48, the user watching both games): the ``spawn.structureless`` variants are seeded
random spots around world spawn, and the same worlds also host every terrain-changing scenario.
Variant 0 IS world spawn, where ``portal.lava_pool_cast`` v0 generated a lava pool and
``nether.structure_search`` built an obsidian portal (the player stood on lava). Variant 1 is a snowy
peak at y 120 the walker cannot leave. Every variant also carries 9-31 earlier S1 attempts' chopped
trees and crafting tables. So the agent started in polluted or freak terrain.

An anchor set (``data/anchor_sets.json``) fixes that:

* ``s1_clean`` (default for S1 / S1b / ``smoke.chop_tree``): typical starts (forest edge, birch / oak
  forest, plains with trees, gentle hills), surface below y 85, no fluid within 12 blocks, no
  player-made block within 64, all in one region at least 1000 blocks from every site a
  terrain-changing scenario can use (:data:`TERRAIN_SITES`, checked by the tests);
* ``s1_stress`` (only when asked for): snowy peak, desert, jungle, swamp, ocean shore.

A segment names its set in ``ScenarioSetup.anchor_set``; its ``variant`` is then the anchor index. The
arena (:meth:`rsg.live.arena.PracticeArena.setup`) starts the scenario on the set's staging variant
(player reset, kit, time, scoring), teleports to the anchor, and restores the anchor's site from its
golden snapshot (taken on first use, after a clean audit), so every attempt starts from the same
untouched terrain whatever the previous attempt chopped or placed.

The oracle places and audits; nothing here is ever an agent input.

CLI (``python -m rsg.live.anchors``)::

    list                                   the sets and anchors
    audit --instance N [--offline] [--legacy] [--set S]
                                           leftovers / fluids / trees near each anchor (--offline: from the
                                           saved region files, no game I/O; --legacy: the structureless
                                           variants and world spawn instead of a set)
    survey X Z --instance N --mutate       teleport there and score the spot as an anchor candidate
    scan X Z --instance N --mutate [--span 36 --step 12]
                                           survey X Z, then audit a grid of spots around it (no more teleports)
    locate [X Z] --biomes a,b --instance N --mutate
                                           /locatebiome as the player (from X Z when given)
    verify --instance N --mutate [--set S] teleport to each anchor, audit it, grab one mod frame
    prepare --instance N --mutate [--set S]
                                           the arena's per-attempt step for every anchor: restore the site
                                           from this instance's golden (take it on first use), clear items
    goldens [--set S]                      compare instance 1's and instance 2's goldens (offline; same world copy?)
"""

from __future__ import annotations

import argparse
import asyncio
import gzip
import json
import math
import sys
import time
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any, Iterable, Literal, Mapping, Sequence

from pydantic import BaseModel, ConfigDict, Field

from .site import box_tiles, restore_commands

Pos = tuple[int, int, int]

DATA_FILE = Path(__file__).with_name("data") / "anchor_sets.json"
SCHEMA = "rsg/anchor-sets@1"

# -- what counts as contamination ---------------------------------------------------------------------------------

BED_IDS = frozenset(f"minecraft:{c}_bed" for c in ("white", "orange", "magenta", "light_blue", "yellow", "lime", "pink", "gray", "light_gray", "cyan", "purple", "blue", "brown", "green", "red", "black"))
LEFTOVER_IDS = frozenset(
    {
        "minecraft:obsidian", "minecraft:crying_obsidian", "minecraft:nether_portal", "minecraft:crafting_table", "minecraft:furnace",
        "minecraft:blast_furnace", "minecraft:smoker", "minecraft:chest", "minecraft:barrel", "minecraft:torch", "minecraft:wall_torch",
        "minecraft:fire", "minecraft:netherrack", "minecraft:magma_block",
    }
    | BED_IDS
)
"""Blocks a scenario or an earlier attempt leaves behind (none is natural on a structureless surface)."""
SURFACE_PLACED_IDS = frozenset({"minecraft:cobblestone", "minecraft:oak_planks", "minecraft:birch_planks", "minecraft:spruce_planks", "minecraft:jungle_planks", "minecraft:acacia_planks", "minecraft:dark_oak_planks"})
"""Natural underground (dungeons, mineshafts, lava meeting water) but placed when at the surface."""
FLUID_IDS = frozenset({"minecraft:water", "minecraft:lava"})
LOG_IDS = frozenset(f"minecraft:{w}_log" for w in ("oak", "birch", "spruce", "jungle", "acacia", "dark_oak"))
NOT_GROUND = frozenset({"minecraft:air", "minecraft:cave_air"}) | LOG_IDS | frozenset(f"minecraft:{w}_leaves" for w in ("oak", "birch", "spruce", "jungle", "acacia", "dark_oak"))

LEFTOVER_RADIUS = 64
FLUID_RADIUS = 12
TREE_RADIUS = 25
MIN_TREES = 3
MAX_SURFACE_Y = 85
SLOPE_RADIUS = 8
MAX_SLOPE = 5  # highest minus lowest ground within SLOPE_RADIUS
MIN_TERRAIN_DISTANCE = 1000.0

# -- where terrain-changing scenarios can build (the mod's procedures; keep in step with OverworldProcedures) --------

WORLD_SPAWN_XZ = (-80, -16)


def _variant_origin(base: tuple[int, int], variant: int, spacing: int) -> tuple[float, float]:
    """``Place.variantOrigin``: variant n sits n * spacing blocks from world spawn on bearing n * 137.5 deg."""
    if variant == 0:
        return float(base[0]), float(base[1])
    b = (variant * 137.50776405) % 360.0
    r = math.radians(b if b < 180.0 else b - 360.0)
    return base[0] - math.sin(r) * spacing * variant, base[1] + math.cos(r) * spacing * variant


TERRAIN_PROCEDURES: tuple[tuple[str, int, int], ...] = (
    ("portal.lava_pool_cast", 400, 96),  # (scenario, variant spacing, search reach: scan chunks / spot radius)
    ("portal.cave_lava_cast", 400, 80),
    ("nether.arrival / nether.structure_search (overworld portal)", 320, 24),
    ("recovery.death (bed)", 200, 24),
    ("survival.night_shelter", 240, 160),
    ("survival.creeper_ambush", 200, 160),
)


def terrain_sites(variants: int = 8) -> list[tuple[str, int, float, float, int]]:
    """Every (scenario, variant, x, z, reach) a terrain-changing scenario can build at in this world."""
    out = []
    for name, spacing, reach in TERRAIN_PROCEDURES:
        for v in range(variants):
            x, z = _variant_origin(WORLD_SPAWN_XZ, v, spacing)
            out.append((name, v, x, z, reach))
    return out


def nearest_terrain_site(x: float, z: float) -> tuple[float, str]:
    """Distance (minus the site's reach) to the closest terrain-changing scenario site, and which."""
    best = (float("inf"), "")
    for name, v, sx, sz, reach in terrain_sites():
        d = math.hypot(x - sx, z - sz) - reach
        if d < best[0]:
            best = (d, f"{name} v{v} at ({sx:.0f}, {sz:.0f})")
    return best


# -- the sets ----------------------------------------------------------------------------------------------------------


class Anchor(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str
    pos: tuple[int, int, int]  # feet block (stand on pos - (0, 1, 0))
    yaw: float = 0.0
    pitch: float = 0.0
    biome: str
    terrain: str = ""  # one line: what the start looks like
    trees: str = ""  # audit summary at selection (trunks within 25, nearest)

    def tp_command(self) -> str:
        x, y, z = self.pos
        return f"/tp @p {x + 0.5} {y} {z + 0.5} {self.yaw:.1f} {self.pitch:.1f}"


class AnchorSet(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str
    kind: Literal["clean", "stress"]
    title: str
    staging_variant: int = Field(..., ge=0)  # spawn.structureless variant the scenario starts on before the teleport
    default_for: tuple[str, ...] = ()
    region: str = ""
    anchors: tuple[Anchor, ...]
    dev: tuple[int, ...] = ()
    held_out: tuple[int, ...] = ()

    def anchor(self, index: int) -> Anchor:
        if not 0 <= index < len(self.anchors):
            raise KeyError(f"anchor set {self.id!r} has {len(self.anchors)} anchors (0..{len(self.anchors) - 1}); variant {index} is out of range")
        return self.anchors[index]


@lru_cache(maxsize=4)
def _load(path: str) -> dict[str, AnchorSet]:
    doc = json.loads(Path(path).read_text())
    if doc.get("schema") != SCHEMA:
        raise ValueError(f"{path}: schema {doc.get('schema')!r}, expected {SCHEMA!r}")
    return {sid: AnchorSet(id=sid, **body) for sid, body in doc["sets"].items()}


def anchor_sets(path: Path | None = None) -> dict[str, AnchorSet]:
    return _load(str(path or DATA_FILE))


def get_set(set_id: str) -> AnchorSet:
    sets = anchor_sets()
    if set_id not in sets:
        raise KeyError(f"unknown anchor set {set_id!r}; known: {', '.join(sorted(sets))}")
    return sets[set_id]


# -- auditing ------------------------------------------------------------------------------------------------------------


@dataclass
class AnchorAudit:
    pos: Pos
    surface_y: int | None
    ground: str | None
    leftovers: list[dict[str, Any]] = field(default_factory=list)  # LEFTOVER_IDS within LEFTOVER_RADIUS
    surface_placed: list[dict[str, Any]] = field(default_factory=list)  # cobblestone / planks at the surface
    fluids: list[dict[str, Any]] = field(default_factory=list)  # within FLUID_RADIUS (horizontal), |dy| <= 6
    trunks: list[dict[str, Any]] = field(default_factory=list)  # tree trunk bases within TREE_RADIUS
    slope: int | None = None
    unloaded: int = 0
    biome: str | None = None

    @property
    def problems(self) -> list[str]:
        out = []
        if self.unloaded:
            out.append(f"{self.unloaded} chunks not loaded / saved")
        if self.leftovers:
            ids = sorted({b["id"].split(":")[-1] for b in self.leftovers})
            out.append(f"{len(self.leftovers)} leftover blocks within {LEFTOVER_RADIUS} ({', '.join(ids)}; nearest {self.leftovers[0]['dist']} b)")
        if self.surface_placed:
            out.append(f"{len(self.surface_placed)} surface cobblestone / planks within {LEFTOVER_RADIUS} (nearest {self.surface_placed[0]['dist']} b)")
        if self.fluids:
            ids = sorted({b["id"].split(":")[-1] for b in self.fluids})
            out.append(f"fluid within {FLUID_RADIUS} ({', '.join(ids)}; nearest {self.fluids[0]['dist']} b)")
        if self.surface_y is not None and self.surface_y >= MAX_SURFACE_Y:
            out.append(f"surface y {self.surface_y} >= {MAX_SURFACE_Y}")
        if len(self.trunks) < MIN_TREES:
            out.append(f"{len(self.trunks)} trees within {TREE_RADIUS} (< {MIN_TREES})")
        if self.slope is not None and self.slope > MAX_SLOPE:
            out.append(f"ground varies {self.slope} blocks within {SLOPE_RADIUS}")
        if self.ground is not None and self.ground in NOT_GROUND | FLUID_IDS:
            out.append(f"stands on {self.ground}")
        return out

    @property
    def contaminated(self) -> bool:
        return bool(self.leftovers or self.surface_placed)

    @property
    def clean(self) -> bool:
        return not self.problems

    def as_dict(self) -> dict[str, Any]:
        near = sorted(t["dist"] for t in self.trunks)
        return {
            "pos": list(self.pos),
            "biome": self.biome,
            "surface_y": self.surface_y,
            "ground": self.ground,
            "clean": self.clean,
            "contaminated": self.contaminated,
            "problems": self.problems,
            "trees_within_25": len(self.trunks),
            "nearest_tree": near[0] if near else None,
            "slope": self.slope,
            "leftovers": self.leftovers[:12],
            "surface_placed": self.surface_placed[:12],
            "fluids": self.fluids[:6],
        }


def _hdist(a: Sequence[float], b: Sequence[float]) -> float:
    return round(math.hypot(a[0] - b[0], a[2] - b[2]), 1)


def classify(pos: Pos, blocks: Iterable[tuple[Pos, str]], *, surface_y: int | None, ground: str | None, heights: Mapping[tuple[int, int], int] | None = None, unloaded: int = 0) -> AnchorAudit:
    """Pure: an :class:`AnchorAudit` from the listed blocks around ``pos`` (any of LEFTOVER / SURFACE_PLACED /
    FLUID / LOG ids; others are ignored) and the ground heights near it."""
    a = AnchorAudit(pos=pos, surface_y=surface_y, ground=ground, unloaded=unloaded)
    logs: set[Pos] = set()
    for p, bid in blocks:
        d = _hdist(p, pos)
        if bid in LEFTOVER_IDS and d <= LEFTOVER_RADIUS:
            a.leftovers.append({"id": bid, "pos": list(p), "dist": d})
        elif bid in SURFACE_PLACED_IDS and d <= LEFTOVER_RADIUS and (surface_y is None or p[1] >= surface_y - 1):
            a.surface_placed.append({"id": bid, "pos": list(p), "dist": d})
        elif bid in FLUID_IDS and d <= FLUID_RADIUS and abs(p[1] - pos[1]) <= 6:
            a.fluids.append({"id": bid, "pos": list(p), "dist": d})
        elif bid in LOG_IDS and d <= TREE_RADIUS:
            logs.add(p)
    for p in sorted(logs):
        if (p[0], p[1] - 1, p[2]) not in logs:
            a.trunks.append({"pos": list(p), "dist": _hdist(p, pos)})
    for lst in (a.leftovers, a.surface_placed, a.fluids, a.trunks):
        lst.sort(key=lambda b: b["dist"])
    if heights:
        near = [h for (x, z), h in heights.items() if math.hypot(x - pos[0], z - pos[2]) <= SLOPE_RADIUS]
        a.slope = (max(near) - min(near)) if near else None
    return a


AUDIT_IDS = LEFTOVER_IDS | SURFACE_PLACED_IDS | FLUID_IDS


def audit_offline(reader: Any, pos: Pos) -> AnchorAudit:
    """Audit ``pos`` from saved region files (:class:`rsg.live.world_files.WorldReader`)."""
    x, y, z = pos
    lo, hi = (x - LEFTOVER_RADIUS, y - 20, z - LEFTOVER_RADIUS), (x + LEFTOVER_RADIUS, y + 33, z + LEFTOVER_RADIUS)
    blocks = list(reader.find(lo, hi, set(AUDIT_IDS)))
    blocks += list(reader.find((x - TREE_RADIUS, y - 8, z - TREE_RADIUS), (x + TREE_RADIUS, y + 24, z + TREE_RADIUS), set(LOG_IDS)))
    heights: dict[tuple[int, int], int] = {}
    for dx in range(-SLOPE_RADIUS, SLOPE_RADIUS + 1):
        for dz in range(-SLOPE_RADIUS, SLOPE_RADIUS + 1):
            h = reader.surface_y(x + dx, z + dz, top=min(255, y + 30), skip=NOT_GROUND | _PLANT_IDS)
            if h is not None:
                heights[(x + dx, z + dz)] = h
    sy = reader.surface_y(x, z, top=min(255, y + 30), skip=NOT_GROUND | _PLANT_IDS)
    g = reader.block(x, y - 1, z)
    a = classify(pos, blocks, surface_y=sy, ground=g[0] if g else None, heights=heights, unloaded=reader.missing_chunks(lo, hi))
    a.biome = reader.biome(x, y, z)
    return a


_PLANT_IDS = frozenset(
    f"minecraft:{b}"
    for b in (
        "grass", "tall_grass", "fern", "large_fern", "dandelion", "poppy", "blue_orchid", "allium", "azure_bluet", "red_tulip", "orange_tulip",
        "white_tulip", "pink_tulip", "oxeye_daisy", "cornflower", "lily_of_the_valley", "sunflower", "lilac", "rose_bush", "peony", "dead_bush",
        "snow", "vine", "lily_pad", "sweet_berry_bush", "brown_mushroom", "red_mushroom", "sugar_cane", "oak_sapling", "birch_sapling", "spruce_sapling",
    )
)


async def wait_loaded(client: Any, center: Pos, *, radius: int, timeout_s: float = 20.0) -> bool:
    """Wait until the chunks within ``radius`` of ``center`` are loaded (block listings never load chunks)."""
    t0 = time.monotonic()
    r = min(48, radius)
    while time.monotonic() - t0 < timeout_s:
        try:
            lo = [center[0] - radius, 0, center[2] - radius]
            hi = [center[0] + radius, 0, center[2] + radius]
            res = await client.state_blocks(min=lo, max=hi, ids=["minecraft:bedrock"], limit=1) if radius > r else await client.state_blocks(center=list(center), radius=r, ids=["minecraft:bedrock"], limit=1)
            if not res.get("unloaded_chunks"):
                return True
        except Exception:  # noqa: BLE001
            pass
        await asyncio.sleep(0.5)
    return False


def _listing(res: Mapping[str, Any]) -> list[tuple[Pos, str]]:
    return [((int(b["pos"][0]), int(b["pos"][1]), int(b["pos"][2])), str(b["id"])) for b in res.get("blocks") or []]


async def ground_column(client: Any, x: int, z: int, *, y_hi: int = 200, y_lo: int = 40) -> tuple[int | None, str | None]:
    """(y of the highest ground block, its id) in column (x, z), ignoring trees, leaves and plants."""
    res = await client.state_blocks(min=[x, y_lo, z], max=[x, y_hi, z], limit=512)
    col = sorted(_listing(res), key=lambda t: -t[0][1])
    for p, bid in col:
        if bid not in NOT_GROUND and bid not in _PLANT_IDS:
            return p[1], bid
    return None, None


async def audit_online(client: Any, pos: Pos) -> AnchorAudit:
    """Audit ``pos`` in the running game (chunks within 64 must be loaded: teleport there first)."""
    x, y, z = pos
    res = await client.state_blocks(min=[x - LEFTOVER_RADIUS, y - 20, z - LEFTOVER_RADIUS], max=[x + LEFTOVER_RADIUS, y + 33, z + LEFTOVER_RADIUS], ids=sorted(AUDIT_IDS), limit=16384)
    blocks = _listing(res)
    unloaded = int(res.get("unloaded_chunks") or 0)
    logs = await client.state_blocks(min=[x - TREE_RADIUS, y - 8, z - TREE_RADIUS], max=[x + TREE_RADIUS, y + 24, z + TREE_RADIUS], ids=sorted(LOG_IDS), limit=16384)
    blocks += _listing(logs)
    near = await client.state_blocks(min=[x - SLOPE_RADIUS, y - 12, z - SLOPE_RADIUS], max=[x + SLOPE_RADIUS, y + 12, z + SLOPE_RADIUS], limit=16384)
    tops: dict[tuple[int, int], int] = {}
    ground_id = None
    for p, bid in _listing(near):
        if bid in NOT_GROUND or bid in _PLANT_IDS or bid in FLUID_IDS:
            continue
        k = (p[0], p[2])
        if p[1] > tops.get(k, -1):
            tops[k] = p[1]
        if p == (x, y - 1, z):
            ground_id = bid
    if ground_id is None:
        for p, bid in _listing(near):
            if p == (x, y - 1, z):
                ground_id = bid
    return classify(pos, blocks, surface_y=tops.get((x, z)), ground=ground_id, heights=tops, unloaded=unloaded)


# -- the site snapshot (golden) and restore ---------------------------------------------------------------------------

SITE_RADIUS = 32
SITE_DY = (-8, 24)
SITE_TILE_CELLS = 16384
MAX_RESTORE = 6000  # more changed blocks than this: the golden does not belong to this world; never apply it
ITEM_TYPES = ("item", "experience_orb")


def site_box(pos: Pos, radius: int = SITE_RADIUS, dy: tuple[int, int] = SITE_DY) -> tuple[Pos, Pos]:
    x, y, z = pos
    return (x - radius, max(0, y + dy[0]), z - radius), (x + radius, min(255, y + dy[1]), z + radius)


async def snapshot_box(client: Any, lo: Pos, hi: Pos) -> tuple[dict[Pos, str], dict[Pos, dict[str, str]]]:
    """Every non-air block in the box (ids and block-state properties)."""
    ids: dict[Pos, str] = {}
    states: dict[Pos, dict[str, str]] = {}
    for slo, shi in box_tiles(lo, hi, max_cells=SITE_TILE_CELLS):
        r = await client.state_blocks(min=list(slo), max=list(shi), limit=SITE_TILE_CELLS)
        if r.get("truncated"):
            raise RuntimeError(f"block box {slo}..{shi} truncated")
        if r.get("unloaded_chunks"):
            raise RuntimeError(f"block box {slo}..{shi} has unloaded chunks")
        for b in r.get("blocks") or []:
            p = (int(b["pos"][0]), int(b["pos"][1]), int(b["pos"][2]))
            ids[p] = str(b["id"])
            if b.get("state"):
                states[p] = {str(k): str(v) for k, v in b["state"].items()}
    return ids, states


def encode_golden(anchor: Anchor, set_id: str, lo: Pos, hi: Pos, ids: Mapping[Pos, str], states: Mapping[Pos, Mapping[str, str]], *, meta: Mapping[str, Any] | None = None) -> dict[str, Any]:
    palette: list[list[Any]] = []
    index: dict[tuple[str, str], int] = {}
    rows = []
    for p in sorted(ids):
        st = dict(sorted((states.get(p) or {}).items()))
        key = (ids[p], json.dumps(st, sort_keys=True))
        if key not in index:
            index[key] = len(palette)
            palette.append([ids[p], st])
        rows.append([p[0], p[1], p[2], index[key]])
    return {"schema": "rsg/anchor-golden@1", "set": set_id, "anchor": anchor.model_dump(mode="json"), "box": [list(lo), list(hi)], "palette": palette, "blocks": rows, **({"meta": dict(meta)} if meta else {})}


def decode_golden(doc: Mapping[str, Any]) -> tuple[Pos, Pos, dict[Pos, str], dict[Pos, dict[str, str]]]:
    pal = doc["palette"]
    ids: dict[Pos, str] = {}
    states: dict[Pos, dict[str, str]] = {}
    for x, y, z, i in doc["blocks"]:
        bid, st = pal[i]
        ids[(x, y, z)] = bid
        if st:
            states[(x, y, z)] = dict(st)
    lo, hi = doc["box"]
    return tuple(lo), tuple(hi), ids, states  # type: ignore[return-value]


def golden_path(anchors_root: Path, instance: int, set_id: str, anchor_id: str) -> Path:
    """``<anchors_root>/i<N>/<set>/<anchor>.json.gz`` (anchors_root: ``<live>/anchors``). Per instance: each
    instance keeps its own world copy, so each keeps its own snapshot."""
    return anchors_root / f"i{instance}" / set_id / f"{anchor_id}.json.gz"


def write_golden(path: Path, doc: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    with gzip.open(tmp, "wt") as f:
        json.dump(doc, f, separators=(",", ":"))
    tmp.replace(path)


def read_golden(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    with gzip.open(path, "rt") as f:
        return json.load(f)


async def place_at_anchor(client: Any, command: Any, anchor: Anchor, set_id: str, *, golden: Path | None, restore: bool = True) -> dict[str, Any]:
    """Teleport to ``anchor``, restore its site from the golden snapshot (or take the golden when the
    site audits clean and none exists), clear dropped items, and audit it. ``command(line)`` sends one
    world command (the arena's, so every line lands in the setup evidence)."""
    out: dict[str, Any] = {"set": set_id, "id": anchor.id, "pos": list(anchor.pos), "yaw": anchor.yaw, "biome": anchor.biome}
    await command(anchor.tp_command())
    out["loaded"] = await wait_loaded(client, anchor.pos, radius=max(SITE_RADIUS, LEFTOVER_RADIUS))
    lo, hi = site_box(anchor.pos)
    if restore and golden is not None:
        doc = read_golden(golden)
        try:
            if doc is not None:
                glo, ghi, gids, gstates = decode_golden(doc)
                cur_ids, cur_states = await snapshot_box(client, glo, ghi)
                cmds = restore_commands(gids, gstates, cur_ids, cur_states)
                if len(cmds) > MAX_RESTORE:
                    out["restore"] = {"skipped": f"{len(cmds)} changed blocks > {MAX_RESTORE}: the golden does not match this world", "golden": str(golden)}
                else:
                    failed = 0
                    for c in cmds:
                        try:
                            await client.world_command(c)
                        except Exception:  # noqa: BLE001
                            failed += 1
                    out["restore"] = {"changed": len(cmds), "failed": failed, "golden": str(golden)}
            else:
                out["restore"] = {"golden": None}
        except Exception as exc:  # noqa: BLE001 - a failed restore is evidence; the attempt still runs (the audit says what is there)
            out["restore"] = {"error": f"{type(exc).__name__}: {exc}"[:300]}
    x, y, z = anchor.pos
    for t in ITEM_TYPES:
        await command(f"/kill @e[type=minecraft:{t},x={x},y={y},z={z},distance=..{LEFTOVER_RADIUS}]")
    try:
        audit = await audit_online(client, anchor.pos)
        out["audit"] = audit.as_dict()
        if restore and golden is not None and out.get("restore", {}).get("golden") is None and not golden.is_file():
            if audit.contaminated or audit.unloaded:
                out["golden"] = {"taken": False, "why": "; ".join(audit.problems)}
            else:
                ids, states = await snapshot_box(client, lo, hi)
                write_golden(golden, encode_golden(anchor, set_id, lo, hi, ids, states, meta={"taken": time.strftime("%Y-%m-%dT%H:%M:%S"), "blocks": len(ids)}))
                out["golden"] = {"taken": True, "path": str(golden), "blocks": len(ids)}
    except Exception as exc:  # noqa: BLE001
        out["audit_error"] = f"{type(exc).__name__}: {exc}"[:300]
    await command(anchor.tp_command())  # the restore may have changed the block under the feet
    return out


# -- legacy positions (the structureless variants seen in the scenario records) ----------------------------------------

LEGACY_SPAWNS: dict[str, Pos] = {
    "world_spawn": (-80, 69, -16),
    "structureless.v0": (-80, 69, -16),
    "structureless.v1": (-664, 121, 729),
    "structureless.v2": (-181, 72, 80),
    "structureless.v3": (-936, 64, 24),
    "structureless.v4": (-1985, 69, 79),
    "structureless.v5": (-385, 63, -263),
    "structureless.v6": (-322, 70, -826),
    "structureless.v7": (-681, 78, -532),
}
"""``spawn.structureless`` v0-v7 as the scenario records give them (instance 1 and 2, identical)."""


# -- CLI ------------------------------------------------------------------------------------------------------------------


def _client(instance: int) -> Any:
    from rsg.practice import oracle_cli

    ns = argparse.Namespace(mode="training", port=None, game_dir=None, instance=instance, input=False, op="")
    return oracle_cli.make_client(ns, None)


def _targets(a: argparse.Namespace) -> list[tuple[str, Pos]]:
    if a.legacy:
        return list(LEGACY_SPAWNS.items())
    sets = [get_set(a.set)] if a.set else list(anchor_sets().values())
    return [(f"{s.id}[{i}] {an.id}", an.pos) for s in sets for i, an in enumerate(s.anchors)]


def _row(name: str, au: AnchorAudit) -> str:
    d = au.as_dict()
    return f"{name:34s} {str(list(au.pos)):22s} {str(d['biome'] or '-'):18s} y={d['surface_y']!s:4s} trees={d['trees_within_25']:<3d} nearest={d['nearest_tree']!s:5s} {'CLEAN' if d['clean'] else ('CONTAMINATED' if d['contaminated'] else 'UNFIT')}: {'; '.join(d['problems']) or '-'}"


async def _cmd_online(a: argparse.Namespace) -> int:
    from rsg.practice.oracle_cli import operator_paused

    client = _client(a.instance)
    await client.connect()
    rows: list[dict[str, Any]] = []
    try:
        if a.cmd == "audit":
            for name, pos in _targets(a):
                au = await audit_online(client, pos)
                rows.append({"name": name, **au.as_dict()})
                print(_row(name, au), flush=True)
        else:
            if not a.mutate:
                print("survey / verify teleport the player: pass --mutate", file=sys.stderr)
                return 2
            if operator_paused():
                print("the operator pause is on; nothing is sent", file=sys.stderr)
                return 2
            if a.cmd == "survey":
                rows.append(await _survey(client, a.x, a.z))
                print(json.dumps(rows[-1], indent=1))
            elif a.cmd == "locate":
                rows = await _locate(client, a)
            elif a.cmd == "scan":
                rows = await _scan(client, a)
            elif a.cmd == "prepare":
                rows = await _prepare(client, a)
            else:
                rows = await _verify(client, a)
    finally:
        await client.close()
    if a.out:
        Path(a.out).parent.mkdir(parents=True, exist_ok=True)
        Path(a.out).write_text(json.dumps(rows, indent=1))
    return 0


async def _survey(client: Any, x: int, z: int) -> dict[str, Any]:
    """Teleport high above (x, z) with slow falling, find the ground once the chunks load, stand on it and
    audit it. Never leaves the player in the air or in water: over a fluid it goes back to where it was
    (2026-10-07 17:07: a survey left the player on open water and it drowned)."""
    me = await client.state_player(inventory=False)
    home = me.get("pos") if me.get("on_ground") and not me.get("in_water") and not me.get("in_lava") and float(me.get("health") or 0) > 0 else None
    await client.world_command("/effect give @p minecraft:slow_falling 30 0 true")
    await client.world_command(f"/tp @p {x + 0.5} 250 {z + 0.5}")
    await wait_loaded(client, (x, 64, z), radius=LEFTOVER_RADIUS)
    gy, gid = await ground_column(client, x, z, y_hi=250, y_lo=1)
    pos = (x, (gy if gy is not None else 63) + 1, z)
    safe = gy is not None and gid not in FLUID_IDS
    if safe:
        await client.world_command(f"/tp @p {x + 0.5} {gy + 1} {z + 0.5}")
    elif home is not None:
        await client.world_command(f"/tp @p {home[0]} {home[1]} {home[2]}")
    await client.world_command("/effect clear @p")
    if gy is None:
        return {"asked": [x, z], "error": "no ground in the column"}
    au = await audit_online(client, pos)
    terrain, why = nearest_terrain_site(pos[0], pos[2])
    return {"asked": [x, z], "pos": list(pos), "ground_id": gid, "terrain_site_distance": round(terrain, 0), "terrain_site": why, **au.as_dict()}


async def _prepare(client: Any, a: argparse.Namespace) -> list[dict[str, Any]]:
    """What the arena does at every attempt start, for each anchor of the set: teleport, restore the site
    from this instance's golden (or take the golden when the site audits clean), clear items, audit."""
    from rsg.practice.instances import game_dir_for, number_of

    from .paths import live_root

    s = get_set(a.set or "s1_clean")
    n = number_of(game_dir_for(a.instance))
    rows = []

    async def cmd(line: str) -> Any:
        return await client.world_command(line)

    for i, an in enumerate(s.anchors):
        out = await place_at_anchor(client, cmd, an, s.id, golden=golden_path(live_root() / "anchors", n, s.id, an.id))
        rows.append({"index": i, **out})
        au = out.get("audit") or {}
        print(f"{s.id}[{i}] {an.id:24s} restore={out.get('restore')} golden={out.get('golden')} clean={au.get('clean')} {'; '.join(au.get('problems') or [])}", flush=True)
    return rows


async def _scan(client: Any, a: argparse.Namespace) -> list[dict[str, Any]]:
    """Survey (X, Z), then audit a grid of ground spots around it (``--span`` blocks, ``--step``) without
    further teleports; print the clean ones, flattest first."""
    first = await _survey(client, a.x, a.z)
    rows = [first]
    for dx in range(-a.span, a.span + 1, a.step):
        for dz in range(-a.span, a.span + 1, a.step):
            if dx == 0 and dz == 0:
                continue
            x, z = a.x + dx, a.z + dz
            gy, gid = await ground_column(client, x, z, y_hi=200, y_lo=1)
            if gy is None:
                continue
            au = await audit_online(client, (x, gy + 1, z))
            rows.append({"asked": [x, z], "pos": [x, gy + 1, z], "ground_id": gid, **au.as_dict()})
    ok = sorted((r for r in rows if r.get("clean")), key=lambda r: (r["slope"] or 0, abs((r["nearest_tree"] or 99) - 8)))
    for r in ok[:8]:
        print(f"CLEAN {r['pos']} ground={str(r['ground_id']).split(':')[-1]} slope={r['slope']} trees={r['trees_within_25']} nearest={r['nearest_tree']}", flush=True)
    print(f"{len(ok)} clean of {len(rows)}", flush=True)
    return rows


async def _locate(client: Any, a: argparse.Namespace) -> list[dict[str, Any]]:
    """``/locatebiome`` (run as the player) for each ``--biomes`` entry, from (X, Z) when given."""
    import re

    p = home = await client.state_player(inventory=False)
    if a.x is not None and a.z is not None:
        await client.world_command("/effect give @p minecraft:slow_falling 60 0 true")
        await client.world_command(f"/tp @p {a.x + 0.5} 200 {a.z + 0.5}")
        p = await client.state_player(inventory=False)
    rows = []
    for b in (a.biomes or "").split(","):
        if not b.strip():
            continue
        r = await client.world_command(f"/locatebiome minecraft:{b.strip()}", as_player=p.get("name") or True)
        text = " ".join(str(f) for f in r.feedback)
        m = re.search(r"\[(-?\d+), [^,]+, (-?\d+)\]", text)
        row = {"biome": b.strip(), "from": [round(v) for v in p["pos"]], "at": [int(m.group(1)), int(m.group(2))] if m else None, "feedback": text[:200]}
        if row["at"]:
            d, why = nearest_terrain_site(*row["at"])
            row["terrain_site_distance"] = round(d)
        rows.append(row)
        print(json.dumps(row), flush=True)
    if p is not home:  # never leave the player high in the air (the slow falling runs out)
        h = home["pos"]
        await client.world_command(f"/tp @p {h[0]} {h[1]} {h[2]}")
        await client.world_command("/effect clear @p")
    return rows


async def _verify(client: Any, a: argparse.Namespace) -> list[dict[str, Any]]:
    """Teleport to each anchor of the set, audit it, and grab one mod frame into ``--frames``."""
    import subprocess

    from rsg.practice.instances import game_dir_for

    s = get_set(a.set or "s1_clean")
    rows = []
    frames = Path(a.frames) if a.frames else None
    for i, an in enumerate(s.anchors):
        await client.world_command(an.tp_command())
        await wait_loaded(client, an.pos, radius=LEFTOVER_RADIUS)
        await asyncio.sleep(a.settle)
        au = await audit_online(client, an.pos)
        p = await client.state_player(inventory=False)
        row = {"index": i, "id": an.id, "player_pos": [round(v, 2) for v in p["pos"]], "on_ground": p.get("on_ground"), "in_water": p.get("in_water"), "in_lava": p.get("in_lava"), **au.as_dict()}
        if frames is not None:
            out = frames / f"{s.id}_{i}_{an.id}"
            cp = subprocess.run([sys.executable, "-m", "rsg.shell.mod_frames", "grab", "--game-dir", str(game_dir_for(a.instance)), "--out", str(out)], capture_output=True, text=True, timeout=60)
            pngs = sorted(out.glob("*.png")) if out.is_dir() else []
            row["frame"] = str(pngs[-1]) if pngs else f"grab failed rc={cp.returncode}: {cp.stderr.strip()[-200:]}"
        rows.append(row)
        print(_row(f"{s.id}[{i}] {an.id}", au) + (f"  frame={row.get('frame')}" if frames else ""), flush=True)
    return rows


def _cmd_offline(a: argparse.Namespace) -> int:
    from rsg.practice.instances import game_dir_for

    from .world_files import WorldReader

    reader = WorldReader(game_dir_for(a.instance))
    rows = []
    for name, pos in _targets(a):
        au = audit_offline(reader, pos)
        rows.append({"name": name, **au.as_dict()})
        print(_row(name, au), flush=True)
    if a.out:
        Path(a.out).parent.mkdir(parents=True, exist_ok=True)
        Path(a.out).write_text(json.dumps(rows, indent=1))
    return 0


def compare_goldens(a: Mapping[str, Any], b: Mapping[str, Any]) -> dict[str, Any]:
    """How two instances' goldens of one anchor differ (same seed and version: worldgen should match)."""
    _, _, ia, sa = decode_golden(a)
    _, _, ib, sb = decode_golden(b)
    diff = [p for p in set(ia) | set(ib) if ia.get(p) != ib.get(p) or sa.get(p, {}) != sb.get(p, {})]
    return {"blocks_a": len(ia), "blocks_b": len(ib), "differ": len(diff), "examples": [[list(p), ia.get(p), ib.get(p)] for p in sorted(diff)[:5]]}


def _cmd_goldens(a: argparse.Namespace) -> int:
    from .paths import live_root

    root = live_root() / "anchors"
    rc = 0
    for s in ([get_set(a.set)] if a.set else list(anchor_sets().values())):
        for an in s.anchors:
            paths = {n: golden_path(root, n, s.id, an.id) for n in (1, 2)}
            have = {n: p for n, p in paths.items() if p.is_file()}
            if len(have) < 2:
                print(f"{s.id}:{an.id:24s} goldens on instance(s) {sorted(have) or '-'}")
                continue
            r = compare_goldens(read_golden(have[1]) or {}, read_golden(have[2]) or {})
            rc = rc or (1 if r["differ"] > 16 else 0)
            print(f"{s.id}:{an.id:24s} i1 {r['blocks_a']} blocks, i2 {r['blocks_b']}, differ {r['differ']} {r['examples'][:2]}")
    return rc


def _cmd_list() -> int:
    for s in anchor_sets().values():
        print(f"{s.id} ({s.kind}): {s.title}; staging variant {s.staging_variant}; default for {', '.join(s.default_for) or '-'}; dev {list(s.dev)} held-out {list(s.held_out)}")
        for i, an in enumerate(s.anchors):
            d, why = nearest_terrain_site(an.pos[0], an.pos[2])
            print(f"  [{i}] {an.id:28s} {str(list(an.pos)):22s} yaw {an.yaw:6.1f}  {an.biome:16s} {d:6.0f} b from terrain scenarios  {an.terrain}")
    return 0


def parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="python -m rsg.live.anchors", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=("list", "audit", "survey", "verify", "locate", "scan", "prepare", "goldens"))
    ap.add_argument("--span", type=int, default=36, help="scan: half-width of the grid")
    ap.add_argument("--step", type=int, default=12, help="scan: grid step")
    ap.add_argument("--biomes", default="", help="locate: comma-separated biome names (without minecraft:)")
    ap.add_argument("x", nargs="?", type=int)
    ap.add_argument("z", nargs="?", type=int)
    ap.add_argument("--instance", type=int, default=1)
    ap.add_argument("--offline", action="store_true", help="audit: read the saved region files (no game I/O)")
    ap.add_argument("--legacy", action="store_true", help="audit: the structureless variants and world spawn")
    ap.add_argument("--set", default=None)
    ap.add_argument("--mutate", action="store_true", help="survey / verify: allowed to teleport the player")
    ap.add_argument("--frames", default=None, help="verify: save one mod frame per anchor under this directory")
    ap.add_argument("--settle", type=float, default=2.0)
    ap.add_argument("--out", default=None, help="write the rows as JSON")
    return ap


def main(argv: Sequence[str] | None = None) -> int:
    a = parser().parse_args(argv)
    if a.cmd == "list":
        return _cmd_list()
    if a.cmd == "goldens":
        return _cmd_goldens(a)
    if a.cmd == "survey" and (a.x is None or a.z is None):
        print("survey needs X Z", file=sys.stderr)
        return 2
    if a.cmd == "audit" and a.offline:
        return _cmd_offline(a)
    return asyncio.run(_cmd_online(a))


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())


__all__ = [
    "AUDIT_IDS", "Anchor", "AnchorAudit", "AnchorSet", "DATA_FILE", "FLUID_IDS", "LEFTOVER_IDS", "LEGACY_SPAWNS", "LOG_IDS",
    "MIN_TERRAIN_DISTANCE", "SURFACE_PLACED_IDS", "TERRAIN_PROCEDURES", "anchor_sets", "audit_offline", "audit_online", "classify",
    "decode_golden", "encode_golden", "get_set", "golden_path", "nearest_terrain_site", "place_at_anchor", "read_golden", "site_box",
    "snapshot_box", "terrain_sites", "wait_loaded", "write_golden",
]

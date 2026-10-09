"""Incident fixtures compiled into a simulator world (docs/STUDY_EARLY_GAME.md section 9.4, F1).

    world = world_from_fixture("rsg/live/data/incidents/leaf_blocked_tree_loop.yaml", seed=0)
    world, report = compile_world(doc, seed=0)          # report: offset, substitutions, block counts

The fixture's coordinates are absolute (the live world); the sim world is the same scene moved so that the terrain
origin's x / z land on 0 / 0 (y is kept: heights matter for falls and descents). ``report["offset"]`` is what was
subtracted. Blocks the simulator does not model (flowers, snow layers, stone variants ...) are replaced by the
nearest block it does model and listed in ``report["substituted"]``: a fixture that depends on a substituted block
(the rose bush the lava detector mistook) is not faithful in the sim, and its ``fidelity`` / ``needs_live`` say so.

The inventory is placed slot by slot (hotbar.N -> main[N], main.N -> main[9+N], offhand, armor.*) with the recorded
durability; health, food, saturation and the day time are set as recorded. Inputs are plain mappings (the fixture's
JSON document) so this module does not import :mod:`rsg.live`; a golden terrain is passed in by the caller.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Mapping

from rsg.core.units import Dimension

from .inventory import SimStack
from .scenarios import _arena, _fill, _place, _set
from .world import SimConfig, SimWorld

__all__ = ["compile_world", "fixture_doc", "sim_block", "world_from_fixture"]

_PLANTS = (
    "poppy", "dandelion", "rose_bush", "peony", "lilac", "sunflower", "blue_orchid", "allium", "azure_bluet", "red_tulip",
    "orange_tulip", "white_tulip", "pink_tulip", "oxeye_daisy", "cornflower", "lily_of_the_valley", "tall_grass", "fern",
    "large_fern", "dead_bush", "sweet_berry_bush", "brown_mushroom", "red_mushroom", "sugar_cane", "vine", "seagrass",
    "tall_seagrass", "kelp", "kelp_plant", "lily_pad",
)
_STONES = ("andesite", "diorite", "granite", "polished_andesite", "polished_diorite", "polished_granite", "mossy_cobblestone", "infested_stone", "clay", "terracotta", "ice", "packed_ice", "blue_ice")
_DIRTS = {"coarse_dirt": "minecraft:dirt", "podzol": "minecraft:grass_block", "mycelium": "minecraft:grass_block", "grass_path": "minecraft:grass_block", "farmland": "minecraft:dirt", "red_sand": "minecraft:sand", "sandstone": "minecraft:stone", "snow": "minecraft:air"}

SLOT_MAIN = {**{f"hotbar.{i}": i for i in range(9)}, **{f"main.{i}": 9 + i for i in range(27)}}


def sim_block(name: str, known: Mapping[str, int]) -> str:
    """The block the simulator places for ``name`` (itself when the simulator models it)."""
    if name in known:
        return name
    n = name.split("[", 1)[0]
    if n in known:
        return n
    base = n.split(":", 1)[-1]
    if base.endswith(("_log", "_wood")):
        return "minecraft:oak_log"
    if base.endswith(("_stem", "_hyphae")):
        return "minecraft:crimson_stem" if "minecraft:crimson_stem" in known else "minecraft:oak_log"
    if base.endswith("_leaves"):
        return "minecraft:oak_leaves"
    if base.endswith("_planks"):
        return "minecraft:oak_planks"
    if base in _PLANTS or base.endswith(("_sapling", "_flower", "_tulip")):
        return "minecraft:grass"  # a non-solid, replaceable plant
    if base in _DIRTS:
        return _DIRTS[base]
    if base in _STONES or base.endswith("_ore"):
        return "minecraft:stone"
    if base in ("flowing_water", "bubble_column"):
        return "minecraft:water"
    if base == "flowing_lava":
        return "minecraft:lava"
    if base in ("cave_air", "void_air"):
        return "minecraft:air"
    return "minecraft:stone"  # anything else: a plain solid block (listed in the report)


def fixture_doc(src: Any) -> dict[str, Any]:
    """The fixture's JSON document from a path (YAML / JSON), a pydantic fixture or a mapping."""
    if isinstance(src, Mapping):
        return dict(src)
    if hasattr(src, "doc") and callable(src.doc):
        return src.doc()
    p = Path(src)
    text = p.read_text()
    if p.suffix in (".yaml", ".yml"):
        import yaml

        return yaml.safe_load(text)
    return json.loads(text)


def _dim(name: str) -> Dimension:
    for d in Dimension:
        if d.value == name or name.endswith(str(d.value).split(":")[-1]):
            return d
    return Dimension.OVERWORLD


def compile_world(src: Any, seed: int = 0, *, golden: Mapping[tuple[int, int, int], str] | None = None, config: SimConfig | None = None) -> tuple[SimWorld, dict[str, Any]]:
    """Build the fixture's world. ``golden``: absolute ``{(x, y, z): id}`` of the anchor golden when the fixture's
    terrain source is ``golden`` (non-air blocks; the box is cleared first)."""
    doc = fixture_doc(src)
    start, ter = doc["start"], doc.get("terrain") or {}
    site = doc.get("site") or {}
    dim = _dim(str(site.get("dimension") or "minecraft:overworld"))
    ox, oy, oz = (int(v) for v in (ter.get("origin") or (int(start["pos"][0] // 1), int(start["pos"][1] // 1), int(start["pos"][2] // 1))))
    cfg = (config or SimConfig()).model_copy(update={"seed": seed, "natural_spawning": False, "passive_mobs": False})
    w = SimWorld(cfg)
    known = w.blocks.by_name
    subs: dict[str, dict[str, Any]] = {}

    def put(name: str) -> str:
        b = sim_block(name, known)
        if b != name:
            e = subs.setdefault(name, {"as": b, "count": 0})
            e["count"] += 1
        return b

    base = ter.get("base") or {}
    if base.get("kind", "flat") == "flat":
        _arena(w, dim, 0, 0, int(base.get("half", 16)), oy, put(str(base.get("floor", "minecraft:grass_block"))), clear=int(base.get("clear", 24)), under=put(str(base.get("under", "minecraft:dirt"))))
    placed = 0
    if ter.get("source") == "golden":
        if not golden:
            raise ValueError("terrain source 'golden' needs the golden blocks (rsg.live.incident resolves them from the anchor set)")
        xs = [p[0] for p in golden]
        ys = [p[1] for p in golden]
        zs = [p[2] for p in golden]
        _fill(w, dim, min(xs) - ox, min(ys), min(zs) - oz, max(xs) - ox, max(ys), max(zs) - oz, "minecraft:air")
        for (x, y, z), name in golden.items():
            _set(w, dim, x - ox, y, z - oz, put(name))
            placed += 1
    blocks = list(ter.get("blocks") or [])
    if ter.get("source") == "capture" and blocks and base.get("kind") == "none":
        xs = [b[0] for b in blocks]
        ys = [b[1] for b in blocks]
        zs = [b[2] for b in blocks]
        _fill(w, dim, min(xs), oy + min(ys), min(zs), max(xs), oy + max(ys), max(zs), "minecraft:air")  # the capture omits air
    for x0, y0, z0, x1, y1, z1, name in ter.get("fills") or []:
        _fill(w, dim, int(x0), oy + int(y0), int(z0), int(x1), oy + int(y1), int(z1), put(str(name)))
        placed += (abs(x1 - x0) + 1) * (abs(y1 - y0) + 1) * (abs(z1 - z0) + 1)
    for dx, dy, dz, name in blocks:
        _set(w, dim, int(dx), oy + int(dy), int(dz), put(str(name)))
        placed += 1
    # the player
    px, py, pz = (float(v) for v in start["pos"])
    _place(w, dim, px - ox, py, pz - oz, float(start.get("yaw") or 0.0), float(start.get("pitch") or 0.0))
    p = w.player
    p.health = float(start.get("health") if start.get("health") is not None else p.max_health)
    p.hunger = int(start.get("food") if start.get("food") is not None else p.hunger)
    if start.get("saturation") is not None:
        p.saturation = float(start["saturation"])
    if start.get("day_time") is not None:
        w.day_time = int(start["day_time"]) % 24000
    inv = p.inventory
    inv.clear()
    for s in start.get("inventory") or []:
        st = SimStack(str(s["item"]), int(s.get("count", 1)), None, int(s.get("damage") or 0))
        slot = str(s["slot"])
        if slot in SLOT_MAIN:
            inv.main[SLOT_MAIN[slot]] = st
        elif slot == "offhand":
            inv.offhand = st
        elif slot.startswith("armor."):
            inv.armor[slot.split(".", 1)[1]] = st
        else:
            raise ValueError(f"unknown slot {slot!r}")
    if start.get("selected") is not None:
        inv.selected = int(start["selected"])
    report = {
        "fixture": doc.get("id"),
        "seed": seed,
        "offset": [ox, 0, oz],
        "origin": [ox, oy, oz],
        "terrain_source": ter.get("source"),
        "blocks_placed": placed,
        "substituted": subs,
        "player": {"pos": [round(p.x, 3), round(p.y, 3), round(p.z, 3)], "health": p.health, "food": p.hunger, "day_time": w.day_time},
        "inventory": sorted((k[0], v) for k, v in inv.counts().items()),
    }
    w.scenario_name = f"incident:{doc.get('id')}"
    w.scenario_meta = {"incident": doc.get("id"), "incident_offset": (ox, 0, oz), "incident_origin": (ox, oy, oz), "compile": report}
    return w, report


def world_from_fixture(src: Any, seed: int = 0, *, golden: Mapping[tuple[int, int, int], str] | None = None) -> SimWorld:
    """The ready :class:`SimWorld` for a fixture (``world.scenario_meta["compile"]`` holds the report)."""
    return compile_world(src, seed, golden=golden)[0]

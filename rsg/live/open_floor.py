"""Pick an open standing spot near where a scenario put the player, in the world as generated.

The user 2026-10-17 (overnight pearls track): "feel free to just spawn an agent in that biome". The mod's warped_forest
procedure stands the player on the first standing spot near the biome sample; on Warped-1 that was a pocket ringed by a
lavafall and 1-wide netherrack corridors, where a boat (1.4 blocks wide) could not be placed four times and an axe hit
knocked the one enderman killed into lava (no pearl); on Warped-2 the 65x17x65 slab around the spot held 346 nylium
blocks among 30k netherrack. Two reads (state.blocks): the floor ids within ``radius`` over +-``dy_search`` (where the
forest floor is densest), then every block around the densest places, where the spot with the most walkable ground and
no lava near is taken; then a teleport. Nothing is built or removed.
"""

from __future__ import annotations

import asyncio
import contextlib
import math
import re
from typing import Any, Iterable

from pydantic import BaseModel, ConfigDict, Field

PASSABLE = ("roots", "sprouts", "vines", "fungus", "fire", "grass", "fern", "flower", "mushroom", "torch", "button", "lever", "rail", "carpet", "sign", "snow")


class OpenFloor(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    floors: tuple[str, ...] = ("minecraft:warped_nylium",)  # blocks a chosen spot stands on
    radius: int = Field(48, ge=4, le=48)  # horizontal half-width of the floor-density search around the player
    dy_search: int = Field(40, ge=4, le=48)  # its vertical half-height
    dy: int = Field(8, ge=2, le=16)  # vertical half-height of the box read around a dense place
    box: int = Field(16, ge=6, le=24)  # its horizontal half-width (spots within box - min_lava of its centre are scored)
    places: int = Field(10, ge=1, le=16)  # dense places tried, densest first
    mobs: tuple[str, ...] = ()  # rank qualifying spots by how many of these stand within mob_radius (then openness)
    mob_radius: float = Field(24.0, ge=4.0, le=64.0)
    # wall seconds the world runs before the read: a freshly generated world has no mobs yet when the scenario places
    # the player (Warped-6: 0 endermen within 96 blocks at placement; Warped-5 had 29 ten minutes in)
    mob_wait_s: float = Field(0.0, ge=0.0, le=180.0)
    around: int = Field(5, ge=2, le=8)  # the openness square's half-width
    min_lava: float = Field(10.0, ge=0.0)  # blocks from any lava (horizontal, within the slab)
    min_open: float = Field(0.6, ge=0.0, le=1.0)  # share of the openness square that must be walkable


def _passable(bid: str) -> bool:
    return any(w in bid for w in PASSABLE)


def dense_places(floors: Iterable[dict[str, Any]], n: int) -> list[tuple[int, int, int]]:
    """The centres of the ``n`` 4-block cells with the most floor blocks within +-8 horizontally and +-4 vertically
    (cells at least 16 blocks apart)."""
    grid: dict[tuple[int, int, int], int] = {}
    for b in floors:
        p = b.get("pos") or ()
        if len(p) == 3:
            k = (int(p[0]) // 4, int(p[1]) // 4, int(p[2]) // 4)
            grid[k] = grid.get(k, 0) + 1
    scored = sorted(((sum(grid.get((gx + dx, gy + dy, gz + dz), 0) for dx in range(-2, 3) for dz in range(-2, 3) for dy in (-1, 0, 1)),
                      (gx * 4 + 2, gy * 4 + 2, gz * 4 + 2)) for (gx, gy, gz) in grid), reverse=True)
    out: list[tuple[int, int, int]] = []
    for _, c in scored:
        if all(math.hypot(c[0] - o[0], c[2] - o[2]) >= 16 or abs(c[1] - o[1]) >= 12 for o in out):
            out.append(c)
        if len(out) >= n:
            break
    return out


def pick_spot(blocks: Iterable[dict[str, Any]], player: tuple[float, float, float], cfg: OpenFloor, *, within: float | None = None) -> dict[str, Any] | None:
    """The best floor block from a state.blocks answer (non-air blocks only): a floor id with three passable cells
    above it, at least ``min_lava`` from lava, ranked by the share of the (2*around+1)^2 square around it that is
    walkable within one block of its height (standable, two passable cells above), then by distance from the player.
    None when nothing qualifies."""
    solid: set[tuple[int, int, int]] = set()
    lava: list[tuple[int, int, int]] = []
    floors: list[tuple[int, int, int]] = []
    for b in blocks:
        bid = str(b.get("id") or "")
        p = tuple(int(v) for v in b.get("pos") or ())
        if len(p) != 3:
            continue
        if "lava" in bid:
            lava.append(p)  # type: ignore[arg-type]
            continue
        if "water" in bid or _passable(bid):
            continue
        solid.add(p)  # type: ignore[arg-type]
        if bid in cfg.floors:
            floors.append(p)  # type: ignore[arg-type]

    def standable(x: int, y: int, z: int) -> bool:
        return (x, y, z) in solid and (x, y + 1, z) not in solid and (x, y + 2, z) not in solid

    best: tuple[float, float, tuple[int, int, int]] | None = None
    a = cfg.around
    side = (2 * a + 1) ** 2
    for (x, y, z) in floors:
        if not standable(x, y, z) or (x, y + 3, z) in solid:
            continue
        if within is not None and math.hypot(x + 0.5 - player[0], z + 0.5 - player[2]) > within:
            continue
        if lava and min(math.hypot(lx - x, lz - z) for (lx, ly, lz) in lava) < cfg.min_lava:
            continue
        walk = sum(1 for dx in range(-a, a + 1) for dz in range(-a, a + 1) if any(standable(x + dx, y + k, z + dz) for k in (-1, 0, 1)))
        share = walk / side
        if share < cfg.min_open:
            continue
        d = math.hypot(x + 0.5 - player[0], z + 0.5 - player[2])
        key = (share, -d, (x, y, z))
        if best is None or key[:2] > best[:2]:
            best = key
    if best is None:
        return None
    x, y, z = best[2]
    near_lava = min((math.hypot(lx - x, lz - z) for (lx, ly, lz) in lava), default=None)
    return {"floor": [x, y, z], "open_share": round(best[0], 2), "from_player": round(-best[1], 1),
            "lava_distance": None if near_lava is None else round(near_lava, 1), "candidates": len(floors)}


async def move_to_open_floor(client: Any, command: Any, cfg: OpenFloor) -> dict[str, Any]:
    """Find the densest floor near the player, the most open spot there, and teleport onto it (``command``: the arena's
    logged command). The scenario's spot is kept when nothing qualifies."""
    st = dict(await client.state_player(inventory=False))
    pos = (st.get("player") or st).get("pos")
    px, py, pz = (float(v) for v in pos)
    fx, fy, fz = math.floor(px), math.floor(py), math.floor(pz)
    lo = [fx - cfg.radius, max(1, fy - cfg.dy_search), fz - cfg.radius]
    hi = [fx + cfg.radius, min(126, fy + cfg.dy_search), fz + cfg.radius]
    res = await client.state_blocks(min=lo, max=hi, ids=list(cfg.floors), limit=65536)
    places = dense_places(res.get("blocks") or [], cfg.places)
    out: dict[str, Any] = {"from": [round(px, 1), round(py, 1), round(pz, 1)], "search": [lo, hi], "floor_blocks": len(res.get("blocks") or []),
                           "unloaded_chunks": res.get("unloaded_chunks"), "places": [list(c) for c in places], "tried": []}
    mobs: list[tuple[float, float, float]] = []
    if cfg.mobs and cfg.mob_wait_s > 0:
        await asyncio.sleep(cfg.mob_wait_s)
    if cfg.mobs:
        with contextlib.suppress(Exception):
            for e in await client.state_entities(radius=float(cfg.radius) * 2, types=list(cfg.mobs), include_items=False):
                q = e.get("pos") or ()
                if len(q) == 3:
                    mobs.append((float(q[0]), float(q[1]), float(q[2])))
        out["mobs_seen"] = len(mobs)

    def near(spot: dict[str, Any]) -> int:
        x, y, z = spot["floor"]
        return sum(1 for (mx, my, mz) in mobs if math.hypot(mx - x, mz - z) <= cfg.mob_radius and abs(my - y) <= 12)

    best: dict[str, Any] | None = None
    for c in places:
        b = cfg.box
        blocks = await client.state_blocks(min=[c[0] - b, c[1] - cfg.dy, c[2] - b], max=[c[0] + b, c[1] + cfg.dy, c[2] + b], limit=65536)
        spot = pick_spot(blocks.get("blocks") or [], (c[0] + 0.5, c[1], c[2] + 0.5), cfg, within=max(2.0, b - cfg.min_lava))
        if spot is not None and cfg.mobs:
            spot["mobs_near"] = near(spot)
        out["tried"].append({"place": list(c), "spot": spot, "truncated": blocks.get("truncated")})
        if spot is not None and (best is None or (spot.get("mobs_near", 0), spot["open_share"]) > (best.get("mobs_near", 0), best["open_share"] + 0.05)):
            best = spot
    out["spot"] = best
    if best is None:
        out["note"] = "no open floor found: the scenario's spot is kept"
        return out
    x, y, z = best["floor"]
    out["teleport"] = await command(f"/tp @p {x + 0.5} {y + 1} {z + 0.5}")
    return out


class BiomeStart(BaseModel):
    """Stand the player on open floor in the nearest ``biome`` (the game's /locatebiome), in the same generated world.
    The user 2026-10-17: "decent spot in the nether on a real seed ... the plain nether biome" (nether wastes, where
    piglins wander outside bastions)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    biome: str = "minecraft:nether_wastes"
    dimension: str = "minecraft:the_nether"
    floors: tuple[str, ...] = ("minecraft:netherrack",)
    radius: int = Field(24, ge=8, le=32)  # half-width of the boxes read around the located point
    slabs: tuple[int, ...] = (40, 52, 64, 76, 88)  # centre heights of the boxes read (each +-6)
    min_lava: float = Field(8.0, ge=0.0)
    min_open: float = Field(0.6, ge=0.0, le=1.0)
    load_s: float = Field(6.0, ge=0.0, le=60.0)  # wall seconds for the force-loaded chunks to generate


LOCATED = re.compile(r"\[(-?\d+), ~, (-?\d+)\]")


async def move_to_biome(client: Any, command: Any, cfg: BiomeStart) -> dict[str, Any]:
    """/locatebiome from the player, force-load the chunks there, pick the most open floor 10+ from lava over a few
    height slabs (pick_spot), teleport, and release the chunks. The scenario's spot is kept when nothing qualifies."""
    out: dict[str, Any] = {"biome": cfg.biome}
    loc = await command(f"/execute at @p run locatebiome {cfg.biome}")
    m = LOCATED.search(" ".join(str(x) for x in (loc.get("feedback") or [])))
    out["locate"] = loc.get("feedback")
    if m is None:
        out["note"] = "biome not located: the scenario's spot is kept"
        return out
    cx, cz = int(m.group(1)), int(m.group(2))
    r = cfg.radius
    area = f"{cx - r} {cz - r} {cx + r} {cz + r}"
    await command(f"/execute in {cfg.dimension} run forceload add {area}")
    try:
        await asyncio.sleep(cfg.load_s)
        best: dict[str, Any] | None = None
        out["tried"] = []
        for y0 in cfg.slabs:
            res = await client.state_blocks(min=[cx - r, y0 - 6, cz - r], max=[cx + r, y0 + 6, cz + r], limit=65536)
            near = await _in_dimension(client, res, cfg)
            spot = pick_spot(near, (cx + 0.5, float(y0), cz + 0.5), OpenFloor(floors=cfg.floors, min_lava=cfg.min_lava, min_open=cfg.min_open),
                             within=max(4.0, r - cfg.min_lava))
            out["tried"].append({"y": y0, "spot": spot, "unloaded": res.get("unloaded_chunks"), "dimension": res.get("dimension")})
            if spot is not None and (best is None or spot["open_share"] > best["open_share"] + 0.05):
                best = spot
        out["spot"] = best
        if best is None:
            out["note"] = "no open floor found: the scenario's spot is kept"
            return out
        x, y, z = best["floor"]
        out["teleport"] = await command(f"/execute in {cfg.dimension} run tp @p {x + 0.5} {y + 1} {z + 0.5}")
        return out
    finally:
        await command(f"/execute in {cfg.dimension} run forceload remove {area}")


async def _in_dimension(client: Any, res: dict[str, Any], cfg: BiomeStart) -> list[dict[str, Any]]:
    """The blocks of a state.blocks answer, refused when they come from another dimension than ``cfg.dimension``."""
    dim = res.get("dimension")
    if dim is not None and str(dim) != cfg.dimension:
        return []
    return list(res.get("blocks") or [])

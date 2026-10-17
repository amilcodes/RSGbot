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


def pick_spot(blocks: Iterable[dict[str, Any]], player: tuple[float, float, float], cfg: OpenFloor, *, within: float | None = None, ytop: int | None = None, ceiling: int | None = None) -> dict[str, Any] | None:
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
        if ytop is not None and y + 3 > ytop:
            continue  # the air over it lies above the box that was read: unknown
        if ceiling is not None:
            # a roof within `ceiling` blocks over most of the 5x5 around: too low for a ghast (4 blocks) to come in
            roofed = sum(1 for dx in range(-2, 3) for dz in range(-2, 3)
                         if any((x + dx, y + k, z + dz) in solid for k in range(3, ceiling + 1)))
            if roofed < 15:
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
    radius: int = Field(32, ge=8, le=48)  # half-width of the boxes read around the located point
    # centre heights of the boxes read (each +-6): the whole height above the lava sea, since /locatebiome names a
    # column, not a floor (Wastes-1: its point was a cavern open from y 34 to 94)
    slabs: tuple[int, ...] = (36, 48, 60, 72, 84, 96, 108)
    biome_within: int = Field(8, ge=0, le=64)  # a candidate counts when /locatebiome from it finds the biome this close
    # a roof this many blocks over the floor (over most of the 5x5 around), or None: G2 (WastesB-6, 2026-10-17) stood on
    # open floor in a big cavern and a ghast killed it 10 s in, before its first decision
    ceiling: int | None = Field(6, ge=3, le=12)
    spread: int = Field(128, ge=16, le=512)  # also locate from points this far out on each axis
    areas: int = Field(4, ge=1, le=5)  # located areas tried, in the order found
    required: bool = True  # no qualifying floor ends the attempt at setup instead of playing in another biome
    # then, after mob_wait_s of natural spawning, stand on open floor beside the largest group of these (none of
    # avoid within 16 blocks of it): WastesB-3 / Wastes-5 spent their first minutes on ledges and in fire craters
    # without seeing a piglin
    mobs: tuple[str, ...] = ()
    avoid: tuple[str, ...] = ("minecraft:piglin_brute", "minecraft:hoglin")
    mob_wait_s: float = Field(45.0, ge=0.0, le=180.0)
    min_lava: float = Field(8.0, ge=0.0)
    min_open: float = Field(0.6, ge=0.0, le=1.0)
    load_s: float = Field(6.0, ge=0.0, le=60.0)  # wall seconds before the first generation check
    settle_s: float = Field(45.0, ge=0.0, le=180.0)  # at most this long for the block count to stop growing


LOCATED = re.compile(r"\[(-?\d+), ~, (-?\d+)\]")
BLOCKS_AWAY = re.compile(r"\((\d+) blocks? away\)")


async def move_to_biome(client: Any, command: Any, cfg: BiomeStart) -> dict[str, Any]:
    """/locatebiome from the player and from points ``cfg.spread`` blocks out on each axis; for each area found, nearest
    first: force-load it, wait for generation, pick the most open floor 8+ from lava over the whole height (pick_spot),
    keep it only if /locatebiome from the floor finds the biome there and the body cells are air, teleport, release the
    chunks. The scenario's spot is kept when no area qualifies.

    The search runs in spectator mode (survival again at the end): it takes a minute or more with the world running, and
    in survival the player stood in the Nether meanwhile (WastesB-6, 2026-10-17: killed by a ghast before the first
    decision; Wastes-10: 20 -> 13). ``@a`` (one player) because ``@p`` skips spectators. A roofed floor in any area is
    taken over an open one found earlier."""
    out: dict[str, Any] = {"biome": cfg.biome, "areas": []}
    await _slow_command(command, "/gamemode spectator @a")
    try:
        await _search_biome(client, command, cfg, out)
    finally:
        await _slow_command(command, "/gamemode survival @a")
    if cfg.mobs and out.get("spot") is not None:
        with contextlib.suppress(Exception):
            out["near_mobs"] = await _to_mobs(client, command, cfg)  # in survival: spectators do not make mobs spawn
    return out


async def _search_biome(client: Any, command: Any, cfg: BiomeStart, out: dict[str, Any]) -> dict[str, Any]:
    centres: list[tuple[int, int]] = []
    for dx, dz in ((0, 0), (cfg.spread, 0), (-cfg.spread, 0), (0, cfg.spread), (0, -cfg.spread)):
        at = "at @a" if (dx, dz) == (0, 0) else f"at @a positioned ~{dx} ~ ~{dz}"
        loc = await _slow_command(command, f"/execute {at} run locatebiome {cfg.biome}")
        m = LOCATED.search(" ".join(str(x) for x in (loc.get("feedback") or [])))
        if (dx, dz) == (0, 0):
            out["locate"] = loc.get("feedback")
        if m is not None:
            c = (int(m.group(1)), int(m.group(2)))
            if all(math.hypot(c[0] - o[0], c[1] - o[1]) > 2 * cfg.radius for o in centres):
                centres.append(c)
    chosen = None
    for cx, cz in centres[: cfg.areas]:
        area = await _try_area(client, command, cfg, cx, cz)
        out["areas"].append(area)
        spot = area.get("spot")
        if spot is None:
            continue
        if cfg.ceiling is None or spot.get("roofed"):
            chosen = spot
            break
        chosen = chosen or spot  # open floor: kept unless a later area has a roofed one
    if chosen is not None:
        x, y, z = chosen["floor"]
        out["spot"] = chosen
        out["teleport"] = await _slow_command(command, f"/execute in {cfg.dimension} run tp @a {x + 0.5} {y + 1} {z + 0.5}")
        return out
    out["spot"] = None
    out["note"] = "no open floor found in the biome: the scenario's spot is kept"
    return out


async def _try_area(client: Any, command: Any, cfg: BiomeStart, cx: int, cz: int) -> dict[str, Any]:
    r = cfg.radius
    out: dict[str, Any] = {"centre": [cx, cz]}
    area = f"{cx - r} {cz - r} {cx + r} {cz + r}"
    await _slow_command(command, f"/execute in {cfg.dimension} run forceload add {area}")
    try:
        # force-loaded chunks generate in the background, and a section not yet generated reads as air (WastesB-1,
        # 2026-10-17: a solid layer read as open floor, the player was teleported into netherrack and suffocated):
        # wait until the column's block count stops growing
        await asyncio.sleep(cfg.load_s)
        counts: list[int] = []
        t_end = asyncio.get_running_loop().time() + cfg.settle_s
        while True:
            res = await client.state_blocks(min=[cx - r, min(cfg.slabs) - 6, cz - r], max=[cx + r, max(cfg.slabs) + 6, cz + r], limit=1)
            counts.append(int(res.get("matched") or 0))
            if (len(counts) >= 2 and counts[-1] == counts[-2] and counts[-1] > 0) or asyncio.get_running_loop().time() > t_end:
                break
            await asyncio.sleep(3.0)
        out["generation_counts"] = counts
        candidates: list[dict[str, Any]] = []
        for y0 in cfg.slabs:
            res = await client.state_blocks(min=[cx - r, y0 - 6, cz - r], max=[cx + r, y0 + 6, cz + r], limit=65536)
            near = await _in_dimension(client, res, cfg)
            of = OpenFloor(floors=cfg.floors, min_lava=cfg.min_lava, min_open=cfg.min_open)
            spot = pick_spot(near, (cx + 0.5, float(y0), cz + 0.5), of, within=max(4.0, r - cfg.min_lava), ytop=y0 + 6, ceiling=cfg.ceiling)
            if spot is not None:
                spot["roofed"] = cfg.ceiling is not None
            elif cfg.ceiling is not None:
                # a roofed floor is preferred, not required (Wastes-10, 2026-10-17: no roof within 6 anywhere, the start failed)
                spot = pick_spot(near, (cx + 0.5, float(y0), cz + 0.5), of, within=max(4.0, r - cfg.min_lava), ytop=y0 + 6)
                if spot is not None:
                    spot["roofed"] = False
            if spot is not None:
                candidates.append(spot)
        candidates.sort(key=lambda s: (not s.get("roofed"), -s["open_share"]))
        best = None
        for spot in candidates[:6]:
            x, y, z = spot["floor"]
            # nether biomes are 3D: the floor itself must be in the biome
            here = await _slow_command(command, f"/execute in {cfg.dimension} positioned {x} {y + 1} {z} run locatebiome {cfg.biome}")
            dist = BLOCKS_AWAY.search(" ".join(str(v) for v in (here.get("feedback") or [])))
            if dist is None or int(dist.group(1)) > cfg.biome_within:
                out.setdefault("rejected", []).append({"floor": [x, y, z], "biome_away": dist and int(dist.group(1))})
                continue
            # the cells the body will fill, read again: air at the feet and head, a solid floor under them
            cells = await client.state_blocks(min=[x, y, z], max=[x, y + 2, z], limit=8)
            solid = {tuple(int(v) for v in b["pos"]) for b in (cells.get("blocks") or []) if not _passable(str(b.get("id") or ""))}
            if (x, y, z) not in solid or (x, y + 1, z) in solid or (x, y + 2, z) in solid:
                out.setdefault("rejected", []).append({"floor": [x, y, z], "solid": sorted(solid)})
                continue
            best = spot
            break
        out["spot"] = best
        return out
    finally:
        await _slow_command(command, f"/execute in {cfg.dimension} run forceload remove {area}")


async def _to_mobs(client: Any, command: Any, cfg: BiomeStart) -> dict[str, Any]:
    """After cfg.mob_wait_s, stand on open floor within ~8 blocks of the largest group of cfg.mobs within 64 blocks
    (a group with any cfg.avoid within 16 is skipped). Nothing happens when no group qualifies."""
    await asyncio.sleep(cfg.mob_wait_s)
    ents = await client.state_entities(radius=64.0, types=list(cfg.mobs) + list(cfg.avoid), include_items=False)
    pts = [(str(e.get("type")), tuple(float(v) for v in e.get("pos") or ())) for e in ents]
    mobs = [p for k, p in pts if k in cfg.mobs and len(p) == 3]
    bad = [p for k, p in pts if k in cfg.avoid and len(p) == 3]
    out: dict[str, Any] = {"mobs": len(mobs), "avoid": len(bad)}
    groups = sorted(((sum(1 for q in mobs if math.dist(m, q) <= 8), m) for m in mobs
                     if all(math.dist(m, b) > 16 for b in bad)), key=lambda g: -g[0])
    for size, (mx, my, mz) in groups[:4]:
        x0, y0, z0 = math.floor(mx), math.floor(my), math.floor(mz)
        res = await client.state_blocks(min=[x0 - 12, y0 - 6, z0 - 12], max=[x0 + 12, y0 + 6, z0 + 12], limit=65536)
        spot = pick_spot(res.get("blocks") or [], (mx, my, mz), OpenFloor(floors=cfg.floors, min_lava=cfg.min_lava, min_open=0.4, around=3),
                         within=8.0, ytop=y0 + 6)
        if spot is None:
            continue
        x, y, z = spot["floor"]
        cells = await client.state_blocks(min=[x, y, z], max=[x, y + 2, z], limit=8)
        solid = {tuple(int(v) for v in b["pos"]) for b in (cells.get("blocks") or []) if not _passable(str(b.get("id") or ""))}
        if (x, y, z) not in solid or (x, y + 1, z) in solid or (x, y + 2, z) in solid:
            continue
        out.update(group=size, spot=spot)
        out["teleport"] = await _slow_command(command, f"/execute in {cfg.dimension} run tp @a {x + 0.5} {y + 1} {z + 0.5}")
        return out
    out["note"] = "no group with open floor beside it"
    return out


async def _slow_command(command: Any, line: str) -> dict[str, Any]:
    """A biome-start command (/locatebiome, forceload, tp): up to 30 s (Wastes-2 and Wastes-4, 2026-10-17: a locate and
    then another command exceeded the default 5 s, and the whole start fell back to the scenario's spot); a failure
    gives no feedback instead of ending the search."""
    try:
        try:
            return await command(line, timeout_s=30.0)
        except TypeError:
            return await command(line)
    except Exception as exc:  # noqa: BLE001 - this origin is skipped
        return {"feedback": [], "error": f"{type(exc).__name__}: {exc}"}


async def _in_dimension(client: Any, res: dict[str, Any], cfg: BiomeStart) -> list[dict[str, Any]]:
    """The blocks of a state.blocks answer, refused when they come from another dimension than ``cfg.dimension``."""
    dim = res.get("dimension")
    if dim is not None and str(dim) != cfg.dimension:
        return []
    return list(res.get("blocks") or [])

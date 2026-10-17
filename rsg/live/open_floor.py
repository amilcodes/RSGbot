"""Pick an open standing spot near where a scenario put the player, in the world as generated.

The user 2026-10-17 (overnight pearls track): "feel free to just spawn an agent in that biome". The mod's warped_forest
procedure stands the player on the first standing spot near the biome sample; on Warped-1 that was a pocket ringed by a
lavafall and 1-wide netherrack corridors, where a boat (1.4 blocks wide) could not be placed four times and an axe hit
knocked the one enderman killed into lava (no pearl). This reads the blocks in a slab around the player (state.blocks)
and teleports to the floor block with the most walkable ground around it and no lava near. Nothing is built or removed.
"""

from __future__ import annotations

import math
from typing import Any, Iterable

from pydantic import BaseModel, ConfigDict, Field

PASSABLE = ("roots", "sprouts", "vines", "fungus", "fire", "grass", "fern", "flower", "mushroom", "torch", "button", "lever", "rail", "carpet", "sign", "snow")


class OpenFloor(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    floors: tuple[str, ...] = ("minecraft:warped_nylium",)  # blocks a chosen spot stands on
    radius: int = Field(32, ge=4, le=48)  # horizontal search box half-width around the player
    dy: int = Field(8, ge=2, le=16)  # vertical half-height of the slab
    around: int = Field(5, ge=2, le=8)  # the openness square's half-width
    min_lava: float = Field(10.0, ge=0.0)  # blocks from any lava (horizontal, within the slab)
    min_open: float = Field(0.6, ge=0.0, le=1.0)  # share of the openness square that must be walkable


def _passable(bid: str) -> bool:
    return any(w in bid for w in PASSABLE)


def pick_spot(blocks: Iterable[dict[str, Any]], player: tuple[float, float, float], cfg: OpenFloor) -> dict[str, Any] | None:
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
    """Read the slab around the player and teleport onto the best spot (``command``: the arena's logged command)."""
    st = await client.state_player() if hasattr(client, "state_player") else await client.request("state.player", {})
    st = dict(st)
    pos = (st.get("player") or st).get("pos") or (st.get("player") or st).get("position")
    if isinstance(pos, dict):
        pos = (pos.get("x"), pos.get("y"), pos.get("z"))
    px, py, pz = (float(v) for v in pos)
    lo = [math.floor(px) - cfg.radius, math.floor(py) - cfg.dy, math.floor(pz) - cfg.radius]
    hi = [math.floor(px) + cfg.radius, math.floor(py) + cfg.dy, math.floor(pz) + cfg.radius]
    res = await client.state_blocks(min=lo, max=hi, limit=65536, center=[px, py, pz])
    spot = pick_spot(res.get("blocks") or [], (px, py, pz), cfg)
    out: dict[str, Any] = {"from": [round(px, 1), round(py, 1), round(pz, 1)], "box": [lo, hi], "truncated": res.get("truncated"),
                           "unloaded_chunks": res.get("unloaded_chunks"), "spot": spot}
    if spot is None:
        out["note"] = "no open floor found: the scenario's spot is kept"
        return out
    x, y, z = spot["floor"]
    out["teleport"] = await command(f"/tp @p {x + 0.5} {y + 1} {z + 0.5}")
    return out

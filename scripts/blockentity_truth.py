"""Ground truth for pie-ray checks (practice instance, dev only): chests and spawners within --radius of the player, with
their F3 bearing and distance. Privileged oracle evidence, never an agent input.

    PYTHONPATH=. .venv/bin/python scripts/blockentity_truth.py [--radius 144] [--instance 1]
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--radius", type=int, default=144)
    ap.add_argument("--instance", type=int, default=1)
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    from rsg.practice.oracle_cli import make_client

    c = make_client(argparse.Namespace(mode="training", port=None, game_dir=None, instance=a.instance, input=False, op=""), None)
    await c.connect()
    try:
        p = await c.state_player(inventory=False)
        p = p.get("player", p)
        x, y, z = p["pos"]
        dim = p.get("dimension")
        found = []
        tile = 56  # 56 x 256 x 56 < the op's volume cap
        for dx in range(-a.radius, a.radius, tile):
            for dz in range(-a.radius, a.radius, tile):
                r = await c.request("state.blocks", {"min": [int(x) + dx, 0, int(z) + dz], "max": [int(x) + dx + tile - 1, 255, int(z) + dz + tile - 1],
                                                     "categories": ["spawner", "chest"], "limit": 500})
                found += r.get("blocks", [])
        rows = []
        for b in found:
            bx, by, bz = b["pos"]
            rows.append({"id": b["id"], "pos": b["pos"], "bearing": round(math.degrees(math.atan2(-(bx + 0.5 - x), bz + 0.5 - z))), "distance": round(math.hypot(bx + 0.5 - x, bz + 0.5 - z))})
        rows.sort(key=lambda r: r["distance"])
        if a.json:
            print(json.dumps({"player": [x, y, z], "dimension": dim, "blocks": rows}))
        else:
            for r in rows:
                print(f"{r['id']:28s} {str(r['pos']):22s} bearing {r['bearing']:5d}  distance {r['distance']:4d}")
            print(f"{len(rows)} within {a.radius} of {[round(v, 1) for v in (x, y, z)]} ({dim})")
    finally:
        await c.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))

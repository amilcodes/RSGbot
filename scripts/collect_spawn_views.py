"""Collect labelled spawn-like views for the village screener (TRAINING, bench worlds only: it runs commands).

The screener's job (the user 2026-10-23): look around at a fresh world's spawn and commit to the run only when a village
is in sight (beds and bread), the way RSG runners reset for a good spawn. This collects its data without relaunching the
game per world: in one bench world the player is put on many surface spots far apart, and at each one 8 level views
(yaw 0, 45, ..., 315) are captured through the mod's frame socket with the world frozen. Half the spots are placed
20-150 blocks from a village the oracle located (positives and near misses), half at random (mostly negatives: a
village lies within ~100 blocks of only a few percent of surface spots). The oracle's villages around the spot (their
bounding boxes) are stored for labels only; the screener never sees them.

Each sample: <out>/<id>/v{0..7}.jpg and <out>/<id>/meta.json (spot, time, villages with distance and bearing, the views'
yaws and the horizontal FOV). Labels are decided at training time from meta.json (rsg/screen/village.py).

    PYTHONPATH=. .venv/bin/python scripts/collect_spawn_views.py --instance 1 --out ../live/datasets/spawn_views_v1 --samples 300
"""
from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import math
import random
import shutil
import time
from pathlib import Path
from types import SimpleNamespace

DEG_PER_COUNT = 0.15  # look counts at the default sensitivity (bench 2026-10-18: 300 counts = 45 degrees)
WIDTH = 640
VIEWS = 8
WORLD_HALF = 30000  # random spots within this square (blocks)
NEAR = (20.0, 150.0)  # distance band of the spots placed around a located village
LOAD_S = 5.0  # wall seconds with the world running after a teleport, for the chunks around the spot to load and render
STRUCT_RADIUS_CHUNKS = 12
DISK_FLOOR_GB = 3.0


def save_jpg(img, path: Path) -> None:
    """The frame scaled to WIDTH, as a JPEG."""
    import cv2

    h, w = img.shape[:2]
    small = cv2.resize(img, (WIDTH, int(round(h * WIDTH / w))), interpolation=cv2.INTER_AREA)
    cv2.imwrite(str(path), small if small.shape[-1] == 3 else small[..., :3], [cv2.IMWRITE_JPEG_QUALITY, 90])


def bearing_to(px: float, pz: float, x: float, z: float) -> float:
    """F3 yaw from (px, pz) toward (x, z): 0 south (+Z), 90 west (-X)."""
    return math.degrees(math.atan2(-(x - px), z - pz))


def box_view(px: float, pz: float, b: list[float]) -> dict:
    """Horizontal distance from (px, pz) to a bounding box (x0, y0, z0, x1, y1, z1), the bearing of its centre and the
    yaw span of its corners as seen from the spot."""
    x0, z0, x1, z1 = b[0], b[2], b[3], b[5]
    dx = max(x0 - px, 0.0, px - x1)
    dz = max(z0 - pz, 0.0, pz - z1)
    centre = bearing_to(px, pz, (x0 + x1) / 2, (z0 + z1) / 2)
    yaws = [bearing_to(px, pz, x, z) for x in (x0, x1) for z in (z0, z1)]
    rel = [((y - centre + 180) % 360) - 180 for y in yaws]
    return {"dist": round(math.hypot(dx, dz), 1), "bearing": round(centre, 1), "span": [round(centre + min(rel), 1), round(centre + max(rel), 1)],
            "inside": dx == 0.0 and dz == 0.0}


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--instance", type=int, default=1)
    ap.add_argument("--out", required=True)
    ap.add_argument("--samples", type=int, default=300)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--near-share", type=float, default=0.5)
    a = ap.parse_args()
    rng = random.Random(a.seed)
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)

    from rsg.practice.instances import game_dir_for
    from rsg.practice.oracle_cli import make_client
    from rsg.shell.mod_frames import ModFrameClient, endpoint_from_config, read_mod_config

    import cv2  # noqa: F401 - loaded now: a first import mid-sample stalls the lease's heartbeat

    gd = game_dir_for(a.instance)
    c = make_client(SimpleNamespace(mode="training", port=None, game_dir=None, instance=a.instance, input=True, op=""), None)
    await c.connect()
    st = make_client(SimpleNamespace(mode="training", port=None, game_dir=None, instance=a.instance, input=False, op=""), None)
    await st.connect()
    fc = ModFrameClient(endpoint_from_config(read_mod_config(gd)))
    await asyncio.to_thread(fc.connect)
    lease: str | None = None  # engaged per sample, only for the views: a slow structures.locate blocks the mod's thread
    stop = asyncio.Event()      # and the lease's heartbeats lapse (input suspended, heartbeat_timeout)
    fov = None
    try:
        opts = (gd / "options.txt").read_text().splitlines()
        f = next((l.split(":", 1)[1] for l in opts if l.startswith("fov:")), None)
        fov = 70.0 + 40.0 * float(f) if f is not None else 70.0  # options.txt stores (fov - 70) / 40
    except OSError:
        fov = 70.0

    async def beat() -> None:
        while not stop.is_set():
            await asyncio.sleep(0.1)
            if lease is None:
                continue
            try:
                await c.call("input.heartbeat", {"lease": lease, "held": [], "held_buttons": []})
            except Exception:  # noqa: BLE001
                pass

    async def villages_near(x: float, z: float) -> list[dict]:
        res = await c.call("state.structures", {"kinds": ["village"], "dimension": "minecraft:overworld", "from": [x, 64, z], "radius_chunks": STRUCT_RADIUS_CHUNKS})
        return [s for s in (res.get("structures") or []) if s.get("bounds")]

    async def locate_village(x: float, z: float) -> list[float] | None:
        try:
            res = await c.call("structures.locate", {"kinds": ["village"], "dimension": "minecraft:overworld", "from": [x, 64, z], "max": 1})
        except Exception:  # noqa: BLE001 - a slow or failed locate: a random spot instead
            return None
        ss = [s for s in (res.get("structures") or []) if s.get("bounds")]
        return ss[0]["bounds"] if ss else None

    hb = asyncio.create_task(beat())
    cmd = lambda line: c.world_command(line)  # noqa: E731
    stats = {"samples": 0, "near": 0, "random": 0, "with_village_100": 0, "skipped": 0}
    t0 = time.time()
    done = {p.name for p in out.iterdir() if (p / "meta.json").exists()}
    try:
        for line in ("/gamerule doMobSpawning false", "/gamerule doDaylightCycle false", "/gamerule doWeatherCycle false",
                     "/weather clear", "/effect give @a minecraft:resistance 1000000 255 true", "/effect give @a minecraft:saturation 1000000 1 true"):
            await cmd(line)
        k = 0
        while stats["samples"] < a.samples:
            if shutil.disk_usage(out).free < DISK_FLOOR_GB * 2**30:
                stats["stopped"] = f"free disk under {DISK_FLOOR_GB} GB"  # every spot adds ~3.5 MB of new chunks to the world
                break
            k += 1
            sid = f"{a.seed:02d}{k:05d}"
            if sid in done:
                stats["samples"] += 1
                continue
            await st.call("tick.unfreeze")
            near = rng.random() < a.near_share
            cx, cz = rng.uniform(-WORLD_HALF, WORLD_HALF), rng.uniform(-WORLD_HALF, WORLD_HALF)
            if near:
                b = await locate_village(cx, cz)
                if b is None:
                    near = False
                else:
                    vx, vz = (b[0] + b[3]) / 2, (b[2] + b[5]) / 2
                    r, ang = rng.uniform(*NEAR), rng.uniform(0, 2 * math.pi)
                    cx, cz = vx + r * math.cos(ang), vz + r * math.sin(ang)
            await cmd(f"/time set {rng.randint(0, 3000)}")
            try:
                await cmd(f"execute as @a run spreadplayers {cx:.1f} {cz:.1f} 0 4 false @s")
                await asyncio.sleep(LOAD_S)
            except Exception as exc:  # noqa: BLE001
                if "timeout" not in str(exc).lower():
                    raise
                # generating a far spot's chunks can hold the command past its 5 s: give it time, the position check decides
                stats["slow_teleports"] = stats.get("slow_teleports", 0) + 1
                await asyncio.sleep(3 * LOAD_S)
            pl = await c.state_player(inventory=False)
            pl = pl if isinstance(pl, dict) else pl.model_dump()
            pos = pl.get("pos")
            if not pos or pl.get("in_water") or pl.get("in_lava") or math.hypot(pos[0] - cx, pos[2] - cz) > 8.0:
                stats["skipped"] += 1  # in a fluid, or spreadplayers found no safe ground there and left the player where it was
                continue
            vs = await villages_near(pos[0], pos[2])
            await st.call("tick.freeze")
            await asyncio.sleep(1.0)  # let the client finish meshing the new chunks before the lease starts its 500 ms clock
            lease = (await c.call("input.engage", {}))["lease"]
            sdir = out / sid
            sdir.mkdir(exist_ok=True)
            # the camera's own yaw and pitch, read while the world ran; with the world frozen the server's copy of the
            # rotation is stale, so each turn is counted from the previous one (exact: whole look counts)
            yaw0 = float(pl.get("yaw") or 0.0)
            pitch0 = float(pl.get("pitch") or 0.0)
            yaws = []
            for v in range(VIEWS):
                want = v * 360.0 / VIEWS
                dx = int(round((((want - yaw0 + 180) % 360) - 180) / DEG_PER_COUNT))
                dy = int(round((0.0 - pitch0) / DEG_PER_COUNT))
                for attempt in range(4):
                    try:
                        await c.call("input.events", {"lease": lease, "events": [{"t": "look", "dx": dx, "dy": dy}]})
                        break
                    except Exception as exc:  # noqa: BLE001
                        # the client thread can stall past the lease's 500 ms heartbeat while it builds the chunks of a
                        # new spot: engage again; a refused look was not applied, so the same turn is sent again
                        if "suspended" not in str(exc) or attempt == 3:
                            raise
                        stats["reengaged"] = stats.get("reengaged", 0) + 1
                        await asyncio.sleep(0.5)
                        lease = (await c.call("input.engage", {}))["lease"]
                yaw0, pitch0 = yaw0 + dx * DEG_PER_COUNT, pitch0 + dy * DEG_PER_COUNT
                await asyncio.sleep(0.35)  # frozen: the render thread turns the camera on the next frames
                fr = await asyncio.to_thread(fc.get, scale=1)
                h, w = fr.pixels.shape[:2]
                # off the event loop: the lease's heartbeat must reach the mod every 500 ms
                await asyncio.to_thread(save_jpg, fr.pixels, sdir / f"v{v}.jpg")
                yaws.append(round(((yaw0 + 180) % 360) - 180, 1))
            with contextlib.suppress(Exception):
                await c.call("input.disengage", {"lease": lease})
            lease = None
            meta = {"id": sid, "pos": [round(p, 2) for p in pos], "near": near, "time": None, "fov_v": fov, "aspect": round(w / h, 4),
                    "yaws": yaws, "villages": [{"chunk": s.get("chunk"), "bounds": s["bounds"], **box_view(pos[0], pos[2], s["bounds"])} for s in vs]}
            (sdir / "meta.json").write_text(json.dumps(meta, indent=1))
            stats["samples"] += 1
            stats["near" if near else "random"] += 1
            stats["with_village_100"] += any(v["dist"] <= 100 for v in meta["villages"])
            if stats["samples"] % 10 == 0:
                print(json.dumps({"elapsed_s": round(time.time() - t0), **stats}), flush=True)
    finally:
        stop.set()
        hb.cancel()
        try:
            await st.call("tick.unfreeze")
            await c.call("input.release_all", {})
        finally:
            fc.close()
            await c.close()
            await st.close()
    (out / "stats.json").write_text(json.dumps(stats, indent=1))
    print(json.dumps(stats))


if __name__ == "__main__":
    asyncio.run(main())
